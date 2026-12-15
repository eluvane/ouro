#!/usr/bin/env python3
"""Focused syntax-quality firewall and canonical-fixer suite."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from copy import deepcopy
from dataclasses import dataclass, replace
from functools import partial
from io import StringIO
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Sequence, TextIO
from unittest.mock import patch

from repo_support import bind_relative_path, read_json_value, write_json_atomic
from ourosmith.host import binary
from ourosmith.surface.text_contracts import syntax_cases
from selfhost_module_cache import CachedImportParser, cached_import_parser
import strict_quality_firewall as strict_quality
import syntax_quality_fix as syntax_native

ROOT = Path(__file__).resolve().parents[1]
rel = bind_relative_path(ROOT, resolve=True)
OUT = ROOT / "_build" / "syntax_quality_suite"
EXPECTED_SYNTAX_CODES = {
    "OURO-LINT037",
    "OURO-LINT040",
    "OURO-LINT041",
    "OURO-LINT042",
    "OURO-LINT043",
    "OURO-LINT044",
}
RETIRED_SYNTAX_CODES = {
    "OURO-LINT022",
    "OURO-LINT028",
    "OURO-LINT031",
    "OURO-LINT032",
    "OURO-LINT033",
    "OURO-LINT034",
    "OURO-LINT035",
    "OURO-LINT036",
    "OURO-LINT038",
    "OURO-LINT039",
}


@dataclass
class Check:
    name: str
    status: str
    detail: str


def run(cmd: Sequence[str], *, expect: int | None = 0, stdout: Path | None = None) -> subprocess.CompletedProcess[str]:
    if stdout is not None:
        stdout.parent.mkdir(parents=True, exist_ok=True)
        with stdout.open("w", encoding="utf-8") as f:
            proc = subprocess.run(cmd, cwd=ROOT, text=True, stdout=f, stderr=subprocess.STDOUT)
    else:
        proc = subprocess.run(cmd, cwd=ROOT, text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    if expect is not None and proc.returncode != expect:
        output = "" if stdout is not None else (proc.stdout or "")
        raise AssertionError(f"{rel(Path(cmd[1])) if len(cmd) > 1 and cmd[1].endswith('.py') else cmd[0]} returned {proc.returncode}, expected {expect}\n{output[-4000:]}")
    return proc


_FIX_BINARY: list[Path | None] = [None]


def fix_binary() -> Path:
    """Prepare the native fixer once; the retired CLI wrapper rebuilt it per call."""
    if _FIX_BINARY[0] is None:
        try:
            _FIX_BINARY[0] = syntax_native.prepare_native_fix()
        except (OSError, ValueError) as exc:
            raise AssertionError(f"SYNTAX_FIX: native tool unavailable: {exc}") from exc
    prepared = _FIX_BINARY[0]
    if prepared is None:
        raise AssertionError("SYNTAX_FIX: native tool unavailable")
    return prepared


def fix_cmd(*args: str) -> list[str]:
    """Direct native invocation; file operands keep the wrapper's absolute spelling."""
    resolved = [arg if arg.startswith("--") else str(Path(arg).resolve()) for arg in args]
    return [str(fix_binary()), *resolved]


_STRICT_PREPARATION: list[tuple[Path, Path, dict[str, Any], CachedImportParser] | None] = [None]


def strict_evidence(executable: Path, compiler: Path, *, parse_bytes: CachedImportParser) -> dict[str, Any]:
    from ourosmith.native import receipt_for

    receipt, units, sources = receipt_for(executable, "tools/strict/main.ouro", compiler, parse_bytes=parse_bytes)
    return {"key": receipt["key"], "binary_sha256": receipt["binary_sha256"],
            "units": units, "sources": sources}


def strict_preparation() -> tuple[Path, Path, dict[str, Any], CachedImportParser]:
    if _STRICT_PREPARATION[0] is None:
        from ourosmith.host import prepare_entry

        executable = prepare_entry("tools/strict/main.ouro", "ouro-syntax-quality-scanner")
        compiler = binary("ouro1")
        parse_bytes = cached_import_parser()
        evidence = strict_evidence(executable, compiler, parse_bytes=parse_bytes)
        _STRICT_PREPARATION[0] = executable, compiler, evidence, parse_bytes
    return _STRICT_PREPARATION[0]


def require_strict_unchanged(phase: str) -> None:
    executable, compiler, evidence, parse_bytes = strict_preparation()
    if strict_evidence(executable, compiler, parse_bytes=parse_bytes) != evidence:
        raise ValueError("native strict scanner inputs changed " + phase)


def scan_source(path: Path, text: str, registry: dict[str, dict[str, Any]], profile: str,
                native_fix: Path | None = None) -> list[strict_quality.Finding]:
    executable = strict_preparation()[0]
    require_strict_unchanged("before execution")
    try:
        with patch.object(strict_quality, "_strict_binary", return_value=executable):
            return strict_quality.scan_source(path, text, registry, profile, native_fix)
    finally:
        require_strict_unchanged("during execution")


def run_prepared_strict(argv: Sequence[str], *, output: TextIO) -> int:
    executable = strict_preparation()[0]
    require_strict_unchanged("before execution")
    try:
        return strict_quality.run_native_cli(argv, executable=executable, stdout=output, stderr=output)
    finally:
        require_strict_unchanged("during execution")


def check_strict_preparation() -> Check:
    # Stand-ins cover preparation and transport; all rule fixtures execute the owner.
    previous = _STRICT_PREPARATION[0]
    executable, compiler = OUT / "strict-stand-in", OUT / "producer-stand-in"
    evidence = {"key": "original-key", "binary_sha256": "original-binary",
                "units": ["tools/strict/main.ouro"], "sources": {"unit.ouro": "original"}}
    receipt = evidence, evidence["units"], evidence["sources"]
    outcome = SimpleNamespace(ok=True, status="ok", returncode=0, stdout="[]", stderr="")
    try:
        _STRICT_PREPARATION[0] = None
        with patch("ourosmith.host.prepare_entry", return_value=executable) as prepare, \
                patch(__name__ + ".binary", return_value=compiler), \
                patch("ourosmith.native.receipt_for", return_value=receipt) as receipts, \
                patch("ourosmith.limits.run_limited", return_value=outcome) as scans:
            registry = {"code": {}}
            for text in ("first fixture", "second fixture"):
                if scan_source(OUT / "fixture.ouro", text, registry, "release") != []:
                    raise AssertionError("strict scan transport changed the owner result")
            scans.return_value = SimpleNamespace(ok=True, returncode=0, stdout="release output\n", stderr="release diagnostic\n")
            output = StringIO()
            if run_prepared_strict(["--profile", "release"], output=output) != 0:
                raise AssertionError("prepared strict scanner changed the release status")
            if output.getvalue() != scans.return_value.stdout + scans.return_value.stderr:
                raise AssertionError("prepared strict scanner changed the release log")
            if prepare.call_count != 1 or scans.call_count != 3:
                raise AssertionError("strict scanner was rebuilt or a native scan was missed")
            prepare.assert_called_once_with("tools/strict/main.ouro", "ouro-syntax-quality-scanner")
            if receipts.call_count != 7:
                raise AssertionError("strict scanner skipped initial or per-run receipt checks")
            parse_bytes = receipts.call_args_list[0].kwargs.get("parse_bytes")
            if not isinstance(parse_bytes, CachedImportParser) or any(
                call.kwargs.get("parse_bytes") is not parse_bytes for call in receipts.call_args_list
            ):
                raise AssertionError("strict receipt checks did not share one import parser")
            for call, text in zip(scans.call_args_list[:2], ("first fixture", "second fixture"), strict=True):
                if (call.args[0] != [str(executable), "--scan-source", str(OUT / "fixture.ouro"), "--profile", "release"]
                        or call.kwargs["stdin_text"] != text or call.kwargs["timeout_s"] != 1800
                        or call.kwargs["memory_mb"] != 3072 or call.kwargs["cwd"] != ROOT):
                    raise AssertionError("strict preparation changed a fixture frame or its limits")
            scans.assert_called_with([str(executable), "--profile", "release"], cwd=ROOT,
                                     env=strict_quality.native_env(), timeout_s=1800, memory_mb=3072)
            for stdout, message in (
                ("{}", "native strict scan did not return a JSON array"),
                ("[null]", "native strict scan returned a non-object finding"),
                ('[{"code":"OURO-LINT037"},null]', "native strict scan returned a non-object finding"),
            ):
                scans.return_value = SimpleNamespace(ok=True, status="ok", returncode=0, stdout=stdout, stderr="")
                try:
                    scan_source(OUT / "fixture.ouro", "source", registry, "release")
                except ValueError as error:
                    if str(error) != message:
                        raise AssertionError(f"strict scan returned the wrong error for {stdout}: {error}") from error
                else:
                    raise AssertionError(f"strict scan accepted a malformed response: {stdout}")

        _STRICT_PREPARATION[0] = None
        with patch("ourosmith.host.prepare_entry", side_effect=ValueError("strict build refused")), \
                patch("ourosmith.limits.run_limited") as scans:
            try:
                scan_source(OUT / "fixture.ouro", "source", {}, "release")
            except ValueError as error:
                if str(error) != "strict build refused":
                    raise AssertionError("strict preparation lost the build failure") from error
            else:
                raise AssertionError("strict preparation accepted a refused build")
            if scans.called or _STRICT_PREPARATION[0] is not None:
                raise AssertionError("strict preparation executed or retained a failed build")

        changes = ({**evidence, "key": "changed-producer-or-config"},
                   {**evidence, "binary_sha256": "changed-binary"},
                   {**evidence, "sources": {"unit.ouro": "changed"}},
                   ValueError("missing or stale strict receipt"))
        for run_scan in (
            lambda: scan_source(OUT / "fixture.ouro", "source", {}, "release"),
            lambda: run_prepared_strict(["--profile", "release"], output=StringIO()),
        ):
            for phase in ("before", "during"):
                for changed in changes:
                    _STRICT_PREPARATION[0] = None
                    observations = [evidence, changed] if phase == "before" else [evidence, evidence, changed]
                    with patch("ourosmith.host.prepare_entry", return_value=executable) as prepare, \
                            patch(__name__ + ".binary", return_value=compiler), \
                            patch(__name__ + ".strict_evidence", side_effect=observations), \
                            patch("ourosmith.limits.run_limited", return_value=outcome) as scans:
                        try:
                            run_scan()
                        except ValueError:
                            pass
                        else:
                            raise AssertionError("strict preparation accepted changed inputs " + phase)
                        if prepare.call_count != 1 or scans.call_count != int(phase == "during"):
                            raise AssertionError("strict mutation caused a rebuild or an unsafe scan")
    finally:
        _STRICT_PREPARATION[0] = previous
    return Check("strict-scanner-preparation", "pass", "one preparation, fresh frames/caps, build refusal and 16 mutation guards")


def load_json_object(path: Path) -> dict[str, Any]:
    data, error = read_json_value(path)
    if error is not None:
        raise AssertionError(f"unreadable JSON {rel(path)}: {error}")
    if not isinstance(data, dict):
        raise AssertionError(f"{rel(path)} is not a JSON object")
    return data


def check_rejected_manifest() -> Check:
    path = ROOT / "quality" / "rejected_syntax.json"
    manifest = load_json_object(path)
    diagnostics = load_json_object(ROOT / "quality" / "diagnostics.json").get("diagnostics", [])
    if not isinstance(diagnostics, list):
        raise AssertionError("quality/diagnostics.json diagnostics is not an array")
    registry = {
        item["code"]
        for item in diagnostics
        if isinstance(item, dict) and isinstance(item.get("code"), str)
    }
    codes = {rule["code"] for rule in manifest.get("rules", [])}
    missing = sorted(EXPECTED_SYNTAX_CODES - codes)
    unknown = sorted(codes - registry)
    if missing or unknown:
        raise AssertionError(f"rejected syntax manifest mismatch missing={missing} unknown={unknown}")
    by_code = {rule["code"]: rule for rule in manifest.get("rules", []) if isinstance(rule, dict)}
    live_marked_retired = sorted(
        code for code in EXPECTED_SYNTAX_CODES if by_code.get(code, {}).get("status") == "retired"
    )
    retired_still_deny = sorted(
        code for code in RETIRED_SYNTAX_CODES
        if str(by_code.get(code, {}).get("status") or "").startswith("deny")
    )
    if live_marked_retired or retired_still_deny:
        raise AssertionError(
            f"rejected syntax status mismatch live_marked_retired={live_marked_retired} "
            f"retired_still_deny={retired_still_deny}"
        )
    return Check("rejected-syntax-manifest", "pass", f"{len(codes)} rejected forms registered")


def check_fix_cases() -> list[Check]:
    checks: list[Check] = []
    generated = [(seed, case) for seed in (1, 6) for case in syntax_cases(seed)]
    for seed, case in generated:
        inp = OUT / f"{seed}-{case.name}.in"
        golden = inp.with_suffix(".golden")
        # Materialize the contract's exact LF bytes on Windows as well. The
        # native formatter correctly reports host-inserted CRLF as drift.
        inp.write_text(case.source, encoding="utf-8", newline="")
        golden.write_text(case.expected, encoding="utf-8", newline="")
        for name, contents in case.dependencies:
            dependency = inp.parent / name
            dependency.parent.mkdir(parents=True, exist_ok=True)
            dependency.write_text(contents, encoding="utf-8", newline="")
    # Byte-level selftests accept incomplete editor input. Public preview,
    # check and write require compiler acceptance.
    run([str(fix_binary()), "--selftest", "--fixtures=" + str(OUT),
         "--out=" + str(OUT / "byte-selftest")])
    for seed in (1, 6):
        inp = OUT / f"{seed}-fix-numeral.in"
        original = inp.read_bytes()
        rejected = run(fix_cmd("--write", rel(inp)), expect=1)
        if "compiler rejected" not in rejected.stdout or inp.read_bytes() != original:
            raise AssertionError("incomplete editor input was published or rejection lost its diagnostic")
        checks.append(Check(f"incomplete-write-{seed}", "pass", "compiler refusal preserves input bytes"))
    checks.extend(check_typed_writes(generated))
    return checks


def typed_write_programs(generated):
    # Use distinct definition names so the typed fixtures can share a module.
    typed = []
    for seed in (1, 6):
        parts = []
        for item_seed, case in generated:
            if item_seed != seed or case.name == "combined":
                continue
            for name, contents in case.dependencies:
                # Share the same Nat identity as the root's standard library.
                declaration = "inductive Nat : Type := | Z : Nat | S : Nat -> Nat;\n"
                if not contents.startswith(declaration):
                    raise AssertionError(f"unexpected syntax dependency declaration: {name}")
                library = Path(os.path.relpath(ROOT / "std/types.ouro", OUT)).as_posix()
                rewritten = f'import "{library}";\n' + contents[len(declaration):]
                (OUT / name).write_text(rewritten, encoding="utf-8", newline="")
            label = f"value{seed}_" + case.name.replace("-", "_")
            source = case.source.replace(f"def value{seed} ", f"def {label} ")
            expected = case.automatic.replace(f"def value{seed} ", f"def {label} ")
            review = case.expected != case.automatic
            if case.name == "fix-legacy-bind":
                # Omit the final do statement's semicolon in the typed fixtures.
                # Byte-level fixtures retain the original editor input.
                source = source.replace("; io_pure Nat x;\n", "; io_pure Nat x\n")
                expected = expected.replace("; io_pure Nat x;\n", "; io_pure Nat x\n")
            if case.name == "fix-list-element":
                for_text = "[Nil Nat, Cons Nat Z (Nil Nat)]"
                source = source.replace(for_text, "(" + for_text + " : List (List Nat))")
                expected = expected.replace(for_text, "(" + for_text + " : List (List Nat))")
            parts.append((replace(case, source=source, expected=expected), review))
        combined = replace(parts[0][0], name="combined", source="".join(case.source for case, _ in parts),
                           expected="".join(case.expected for case, _ in parts))
        for case, review in [*parts, (combined, any(review for _, review in parts))]:
            library = "std/runtime.ouro" if case.name in {"fix-legacy-bind", "combined"} else "std/string_prims.ouro"
            prefix = f'import "{Path(os.path.relpath(ROOT / library, OUT)).as_posix()}";\n'
            path = OUT / f"checked-write-{seed}-{case.name}.ouro"
            path.write_text(prefix + case.source, encoding="utf-8", newline="")
            typed.append((path, prefix + case.expected, review))
    return typed


def check_typed_writes(generated) -> list[Check]:
    typed = typed_write_programs(generated)
    inputs = [rel(path) for path, _, _ in typed]
    for path, expected, _review in typed:
        original = path.read_bytes()
        preview = subprocess.run(fix_cmd(rel(path)), cwd=ROOT, capture_output=True, text=True)
        if preview.returncode != 0 or preview.stdout != expected or path.read_bytes() != original:
            raise AssertionError(f"checked preview differs from {rel(path)} contract: {preview.stderr}")
    run(fix_cmd("--write", *inputs))
    for path, expected, review in typed:
        checked = run(fix_cmd("--check", rel(path)), expect=int(review))
        if review and "review-required suggestions (not applied)" not in checked.stdout:
            raise AssertionError("semantic suggestions lost their review-required diagnostic")
        if path.read_text(encoding="utf-8") != expected:
            raise AssertionError(f"compiler-checked write differs from {rel(path)} contract")
        repeated = subprocess.run(fix_cmd("--write", rel(path)), cwd=ROOT, capture_output=True, text=True)
        if repeated.returncode != 0 or repeated.stdout or path.read_text(encoding="utf-8") != expected:
            raise AssertionError(f"checked publication is not idempotent for {rel(path)}: {repeated.stderr}")
    return [Check("checked-syntax-writes", "pass", f"{len(typed)} complete programs; certified writes and review-only semantic suggestions")]


def check_native_fix_boundaries() -> list[Check]:
    cases = {
        "literal-peano": 'def text : String := "S (S (S Z))";\n',
        "literal-bind": 'def text : String := "do x <- action;";\n',
        "comment-bind": '-- do x <- action; S (S (S Z))\ndef value : Nat := 0;\n',
        "distinct-aliases": ('import "alias_source.ouro" as Alpha;\n'
                             'import "alias_source.ouro" as Beta;\n'
                             # A distinct root name avoids a duplicate global during the write check.
                             'def combined : Nat := add Alpha.value Beta.value;\n'),
    }
    library = Path(os.path.relpath(ROOT / "std/string_prims.ouro", OUT)).as_posix()
    prefix = f'import "{library}";\n'
    (OUT / "alias_source.ouro").write_text(prefix + "def value : Nat := 1;\n", encoding="utf-8", newline="")
    checks = []
    for name, source in cases.items():
        prefixed = prefix + source
        path = OUT / f"native-{name}.ouro"
        path.write_text(prefixed, encoding="utf-8", newline="")
        original = path.read_bytes()
        output = OUT / f"native-{name}.out"
        run(fix_cmd(rel(path)), stdout=output)
        if output.read_text(encoding="utf-8") != prefixed:
            raise AssertionError(f"native fixer changed the meaning-bearing text in {name}")
        run(fix_cmd("--write", rel(path)))
        run(fix_cmd("--check", rel(path)))
        if path.read_bytes() != original:
            raise AssertionError(f"native fixer changed a clean file in {name}")
        checks.append(Check("native-" + name, "pass", "literal/alias preservation and idempotence"))
    missing = OUT / "native-missing-import.ouro"
    missing.write_text('import "does-not-exist.ouro";\ndef value : Nat := S (S (S Z));\n',
                       encoding="utf-8", newline="")
    original = missing.read_bytes()
    proc = run(fix_cmd("--write", rel(missing)), expect=1)
    if "cannot read import" not in proc.stdout or missing.read_bytes() != original:
        raise AssertionError("native fixer did not preserve the file on missing import")
    checks.append(Check("native-missing-import", "pass", "public CLI refusal preserves source"))
    return checks


def check_fix_metadata() -> list[Check]:
    # Before and after snapshots do not establish atomicity or compiler acceptance.
    path = OUT / "native-source-metadata.ouro"
    declaration = b"inductive Nat : Type := | Z : Nat | S : Nat -> Nat;\n"
    original = declaration + b"def retained_value : Nat :=0;\n"
    expected = declaration + b"def retained_value : Nat := 0;\n"
    path.write_bytes(original)
    stream = None
    if os.name == "nt":
        import ctypes

        set_attributes = ctypes.WinDLL("kernel32", use_last_error=True).SetFileAttributesW
        set_attributes.argtypes = [ctypes.c_wchar_p, ctypes.c_uint32]
        set_attributes.restype = ctypes.c_int
        # ARCHIVE | NOT_CONTENT_INDEXED: replacement with the artifact
        # publisher currently drops the latter and adds TEMPORARY instead.
        if not set_attributes(str(path), 0x2020):
            raise ctypes.WinError(ctypes.get_last_error())
        stream = Path(str(path) + ":quality-contract")
        stream.write_bytes(b"retained source stream\n")
    else:
        path.chmod(0o640)
    before = path.stat()
    native = str(binary("ouro-fix"))
    run([native, "--write", rel(path)])
    after = path.stat()
    if (path.read_bytes() != expected or before.st_mode != after.st_mode
            or before.st_uid != after.st_uid or before.st_gid != after.st_gid
            or (os.name == "nt" and before.st_file_attributes != after.st_file_attributes)
            or (stream is not None and stream.read_bytes() != b"retained source stream\n")):
        raise AssertionError("public fix changed source metadata or named streams")
    run([native, "--check", rel(path)])
    repeated = run([native, "--write", rel(path)])
    if repeated.stdout or path.read_bytes() != expected:
        raise AssertionError("metadata fixture did not converge through the public CLI")
    detail = "Windows attributes and named stream" if os.name == "nt" else "POSIX mode, owner and group"
    return [Check("native-source-metadata", "pass", detail + " preserved across write/check/repeat")]


def check_literal_protocol() -> list[Check]:
    native = binary("ouro-fix")
    chain = "Nil Nat"
    for _ in range(260):
        chain = "Cons Nat 1 (" + chain + ")"
    cases = {
        "empty": ("", None),
        "closed": ("def items : List Nat := Cons Nat 1 (Nil Nat);\n", "Cons Nat 1 (Nil Nat)"),
        "bare-inner-tail": ("def items := Cons Nat 1 (Cons Nat 2 Nil Nat);\n", "Cons Nat 1 (Cons Nat 2 Nil Nat)"),
        "bare-tail": ("def items := Cons Nat 1 Nil Nat ;\n", "Cons Nat 1 Nil Nat"),
        "different-tail-type": ("def items := Cons Nat 1 (Nil Bool);\n", None),
        "extra-tail-group": ("def items := Cons Nat 1 ((Nil Nat));\n", None),
        "open": ("def items : List Nat := Cons Nat 1 tail;\n", None),
        "literal": ('def text : String := "Cons Nat 1 (Nil Nat)";\n', None),
        "comment": ("-- Cons Nat 1 (Nil Nat)\ndef value : Nat := 0;\n", None),
        "composite": ("def items := Cons (Pair Nat Nat) item (Nil (Pair Nat Nat));\n", None),
        "qualified": ("def items := Cons Alpha.Item item (Nil Alpha.Item);\n", None),
        "unicode": ('-- 日本語\ndef items : List String := Cons String "漢字" (Nil String);\n',
                    'Cons String "漢字" (Nil String)'),
        "large": ("-- " + "source " * 10000 + "\ndef items := Cons Nat 1 (Nil Nat);\n", "Cons Nat 1 (Nil Nat)"),
        "large-clean": ("-- " + "source " * 150000 + "\ndef value : Nat := 0;\n", None),
        "long-chain": ("def items : List Nat := " + chain + ";\n", chain),
        "nil": ("def items : List Nat := Nil Nat;\n", ":= Nil Nat;"),
        "nil-no-semicolon": ("def items := Nil Nat\n", ":= Nil Nat"),
        "nil-spacing": ("def items :=  Nil  Nat ; -- empty\n", ":=  Nil  Nat ;"),
        "nil-unicode": ("-- 日本語\ndef items := Nil String;\n", ":= Nil String;"),
        "nil-comment": ("-- def items := Nil Nat;\n", None),
        "nil-quoted": ('def text : String := ":= Nil Nat --";\n', None),
        "nil-qualified": ("def items := Nil Alpha.Item;\n", None),
        "nil-composite": ("def items := Nil (Pair Nat Nat);\n", None),
        "nil-prefix": ("def items := NilLike Nat;\n", None),
        "nil-next-line": ("def items :=\n Nil Nat;\n", None),
        "nil-trailing-token": ("def items := Nil Nat extra;\n", None),
        "nil-large-comment": ("-- " + "Nil " * 20000 + "\ndef value : Nat := 0;\n", None),
    }
    for name, (source, expression) in cases.items():
        facts = syntax_native.native_literal_facts(source, native)
        spans = [] if expression is None else [(source.index(expression), source.index(expression) + len(expression))]
        # closed_lines retains the separate line-local Cons query; v2 spans
        # additionally contain standalone Nil assignments.
        lines = ({source.count("\n", 0, source.index(expression)) + 1}
                 if expression is not None and expression.startswith("Cons ") else set())
        if facts.spans != spans or facts.closed_lines != lines:
            raise AssertionError(f"native literal facts differ for {name}: {facts}")
    from ourosmith.limits import run_limited

    for name, values, source in (
        ("short", ["4"], "abc"), ("long", ["2"], "abc"), ("missing", [], ""),
        ("extra", ["0", "extra"], ""), ("negative", ["-1"], ""),
        ("option-value", ["--unknown"], ""), ("too-large", ["8388609"], ""),
    ):
        result = run_limited([str(native), "--literal-spans", *values],
                             cwd=ROOT, timeout_s=15, memory_mb=3072, stdin_text=source)
        if result.returncode != 2 or result.stdout or not result.stderr:
            raise AssertionError(f"native literal input contract accepted {name}: {result}")
    source = cases["unicode"][0]
    command = [str(native), "--literal-spans", str(len(source.encode("utf-8")))]
    first = run_limited(command, cwd=ROOT, timeout_s=15, memory_mb=3072, stdin_text=source)
    second = run_limited(command, cwd=ROOT, timeout_s=15, memory_mb=3072, stdin_text=source)
    if not first.ok or not second.ok or first.stdout != second.stdout or first.stderr or second.stderr:
        raise AssertionError("native literal reports are not repeatable")
    return [Check("native-literal-inputs", "pass", f"{len(cases)} real inputs, 7 rejected frames, deterministic reports")]


def check_literal_composition() -> list[Check]:
    native = binary("ouro-fix")
    cases = (
        ("def a := Nil Nat;\ndef b := Cons Nat 1 (Nil Nat);\ndef c := Nil Nat;\n",
         [":= Nil Nat;", "Cons Nat 1 (Nil Nat)", ":= Nil Nat;"], {2}),
        ("def a := Cons Nat 1 (Nil Nat);\ndef b := Nil Nat;\n",
         ["Cons Nat 1 (Nil Nat)", ":= Nil Nat;"], {1}),
        ("def a := Nil Nat;\ndef b := Nil Nat;\n", [":= Nil Nat;", ":= Nil Nat;"], set()),
        ("def a := Cons Nat (let x := Nil Nat\n in 1) (Nil Nat);\n",
         ["Cons Nat (let x := Nil Nat\n in 1) (Nil Nat)"], set()),
        ('def text := r#"\nCons Nat 1 (Nil Nat)\n"#;\ndef items := Nil Nat;\n',
         [":= Nil Nat;"], {2}),
        ("def items :=\n  -- 🙂\n  Cons Nat 1 (Nil Nat);\n",
         ["Cons Nat 1 (Nil Nat)"], {3}),
        ('def items := let label := "é🙂" in Cons Nat 1 (Nil Nat);\n',
         ["Cons Nat 1 (Nil Nat)"], {1}),
    )
    registry = strict_quality.load_registry()[1]
    for source, expressions, closed_lines in cases:
        spans = []
        locations = []
        position = 0
        for expression in expressions:
            start = source.index(expression, position)
            position = start + len(expression)
            spans.append((start, position))
            prefix = source[:start]
            line = prefix.count("\n") + 1
            byte_column = len(prefix.rsplit("\n", 1)[-1].encode("utf-8")) + 1
            locations.append((line, byte_column))
        facts = syntax_native.native_literal_facts(source, native)
        if facts.spans != spans or facts.closed_lines != closed_lines:
            raise AssertionError(f"native literal composition differs: {facts}, expected {spans}")
        # The same bytes under unrelated names must preserve semantic findings.
        reports = []
        for name in ("literal-original.ouro", "renamed 日本語/ordinary.ouro"):
            findings = scan_source(OUT / name, source, registry, "release", native)
            reports.append([{key: value for key, value in finding.__dict__.items() if key != "path"}
                            for finding in findings if finding.code == "OURO-LINT029"])
        if reports[0] != reports[1] or len(reports[0]) != len(spans):
            raise AssertionError("LINT029 depends on source name or duplicates a nested literal")
        actual_locations = [(finding["line"], finding["column"]) for finding in reports[0]]
        if actual_locations != locations:
            raise AssertionError(f"LINT029 byte positions differ: {actual_locations}, expected {locations}")
    return [Check("native-literal-composition", "pass",
                  f"{len(cases)} ordered/disjoint combinations with byte positions and source rename parity")]


def check_literal_report_failures() -> list[Check]:
    clean = {"kind": "ouro.fix-literal-spans.v2", "input_bytes": 3,
             "spans": [[0, 3]], "closed_lines": [1], "complete": True}
    for field, value in (
        ("kind", "unknown"), ("kind", "ouro.fix-literal-spans.v1"),
        ("input_bytes", True), ("input_bytes", 2), ("complete", False),
        ("spans", [[True, 3]]), ("spans", [[0, 4]]), ("spans", [[2, 1]]),
        ("spans", [[0, 2], [1, 3]]), ("closed_lines", [1, 1]), ("closed_lines", [0]),
        ("closed_lines", [2]), ("extra", 0),
    ):
        report = deepcopy(clean)
        report[field] = value
        try:
            syntax_native.validate_literal_report(report, "abc")
        except ValueError:
            continue
        raise AssertionError(f"native literal report accepted damaged {field}={value!r}")
    for status, code, stdout, stderr in (
        ("timeout", None, "", ""), ("oom", None, "", ""), ("spawn-error", None, "", ""),
        ("ok", 1, "{}", ""), ("ok", 0, "{", ""), ("ok", 0, "{}\nextra", ""),
        ("ok", 0, '{"kind":"one","kind":"two"}', ""), ("ok", 0, "{}", "worker error"),
    ):
        outcome = SimpleNamespace(ok=status == "ok" and code == 0, status=status,
                                  returncode=code, stdout=stdout, stderr=stderr)
        # Stand-ins exercise only process/report transport, never rule precision.
        with patch("ourosmith.limits.run_limited", return_value=outcome):
            try:
                syntax_native.native_literal_facts("abc", OUT / "protocol-stand-in")
            except ValueError:
                continue
            raise AssertionError(f"native literal transport accepted {status} exit={code}")
    broken = deepcopy(clean)
    broken["spans"] = [[0, 1]]
    try:
        syntax_native.validate_literal_report(broken, "漢")
    except ValueError:
        pass
    else:
        raise AssertionError("native literal transport accepted a split UTF-8 character")
    return [Check("native-literal-report-errors", "pass", "strict schema and failed process transport")]


def check_native_inventory() -> list[Check]:
    from ourosmith.host import prepare_entry
    from ourosmith.limits import run_limited

    native = prepare_entry("tools/quality/inventory.ouro", "ouro-quality-inputs")
    root = OUT / "native-inventory"
    names = {
        "std/clean.ouro", "std/bad_name.ouro", "std/bad_directory/kept.ouro",
        "std/_build/hidden.ouro", "std/node_modules/package.ouro",
        "tools/generated/output.ouro", "tools/output.generated.ouro",
        "samples/tutorial/04_holes.ouro", "std/漢字 space/--value.ouro",
    }
    for name in names:
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("def value : Nat := 0;\n", encoding="utf-8", newline="")
    empty = root / "empty"
    empty.mkdir(exist_ok=True)
    plain = root / "plain.txt"
    plain.write_text("source", encoding="utf-8")
    strict_visible = {"std/clean.ouro", "std/bad_directory/kept.ouro", "std/漢字 space/--value.ouro"}
    strict_fixtures = strict_visible | {"std/bad_name.ouro", "samples/tutorial/04_holes.ouro"}
    scopes = [str(root)]
    for mode, visibility, expected in (
        ("strict", "exclude", strict_visible), ("strict", "include", strict_fixtures),
        ("clippy", "exclude", names - {"std/_build/hidden.ouro"}), ("clippy", "include", names),
    ):
        command = [str(native), mode, visibility, str(root), *scopes]
        first = run_limited(command, cwd=ROOT, timeout_s=30, memory_mb=3072)
        second = run_limited(command, cwd=ROOT, timeout_s=30, memory_mb=3072)
        if not first.ok or first.stderr or not second.ok or second.stderr or first.stdout != second.stdout:
            raise AssertionError(f"native inventory failed or was not repeatable: {mode}/{visibility}: {first}")
        report = json.loads(first.stdout)
        expected_report = {"kind": "ouro.quality-inputs.v1", "mode": mode, "include_fixtures": visibility == "include",
                           "root": root.as_posix(), "scopes": scopes, "files": sorted((root / p).as_posix() for p in expected),
                           "complete": True}
        expected_text = json.dumps(expected_report, ensure_ascii=False, separators=(",", ":")) + "\n"
        if report != expected_report or first.stdout != expected_text:
            raise AssertionError(f"native inventory policy differs for {mode}/{visibility}: {report}")
    single = root / "std/漢字 space/--value.ouro"
    overlapping = [str(single.parent), str(single), str(single.parent / ".." / single.parent.name / single.name)]
    result = run_limited([str(native), "strict", "include", str(root), *overlapping],
                         cwd=ROOT, timeout_s=30, memory_mb=3072)
    if not result.ok or result.stderr or json.loads(result.stdout)["files"] != [single.as_posix()]:
        raise AssertionError("native inventory lost Unicode or duplicated overlapping roots")
    rejected = (
        ([], 2), (["unknown", "include", str(root), str(single)], 2),
        (["strict", "unknown", str(root), str(single)], 2),
        (["strict", "include", str(root)], 2),
        (["strict", "include", str(root), str(empty)], 1),
        (["strict", "include", str(root), str(plain)], 1),
        (["strict", "include", str(root), str(root / "missing")], 1),
        (["strict", "include", str(root), str(single), str(root / "missing")], 1),
        (["strict", "include", str(single), str(single)], 1),
        (["strict", "include", str(root), str(ROOT / "std")], 1),
    )
    for values, code in rejected:
        result = run_limited([str(native), *values], cwd=ROOT, timeout_s=30, memory_mb=3072)
        if result.returncode != code or result.stdout or not result.stderr:
            raise AssertionError(f"native inventory accepted invalid input {values}: {result}")
    link = root / "unsafe-link"
    if os.name == "nt":
        created = subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(root / "std")],
                                 text=True, capture_output=True, check=False)
        if created.returncode:
            raise AssertionError("cannot prepare inventory junction test: " + created.stderr)
    else:
        link.symlink_to(root / "std", target_is_directory=True)
    try:
        for scope in (link, root):
            result = run_limited([str(native), "strict", "include", str(root), str(scope)],
                                 cwd=ROOT, timeout_s=30, memory_mb=3072)
            if result.returncode != 1 or result.stdout or not result.stderr:
                raise AssertionError("native inventory accepted a linked root or published a partial walk")
    finally:
        if os.name == "nt":
            link.rmdir()
        else:
            link.unlink()
    requested = [str(single)]
    clean = {"kind": "ouro.quality-inputs.v1", "mode": "strict", "include_fixtures": True,
             "root": ROOT.as_posix(), "scopes": requested, "files": [single.as_posix()], "complete": True}
    for field, value in (
        ("complete", False), ("complete", 1), ("files", []), ("files", [single.as_posix()] * 2),
        ("files", [plain.as_posix()]), ("files", [str(root / "missing.ouro")]),
        ("files", [(root / "std/clean.ouro").as_posix()]), ("scopes", []),
        ("root", root.as_posix()), ("mode", "clippy"), ("include_fixtures", 1), ("extra", 0),
    ):
        broken = dict(clean)
        broken[field] = value
        outcome = SimpleNamespace(ok=True, status="ok", returncode=0, stdout=json.dumps(broken), stderr="")
        # Stand-ins verify report transport, after real binaries established selection.
        with patch("ourosmith.host.prepare_entry", return_value=native), patch("ourosmith.limits.run_limited", return_value=outcome):
            try:
                syntax_native.native_quality_inventory("strict", requested, True)
            except ValueError:
                continue
        raise AssertionError(f"native inventory accepted damaged report field {field}")
    return [Check("native-quality-inventory", "pass", "4 policies, deterministic/overlapping Unicode scopes, 12 rejected inputs, 12 damaged reports")]


def check_inventory_scale() -> list[Check]:
    from ourosmith.limits import run_limited

    native = binary("ouro-quality-inputs")
    root = OUT / "inventory-scale"
    root.mkdir(exist_ok=True)
    names = [f"source-{index:05d}.ouro" for index in range(4096)]
    for name in reversed(names):
        (root / name).write_bytes(b"def value : Nat := 0;\n")
    command = [str(native), "strict", "include", str(ROOT), str(root)]
    # Leave space for the independent observer inside the enclosing 3 GiB job.
    result = run_limited(command, cwd=ROOT, timeout_s=60, memory_mb=2944)
    expected = [str((root / name).as_posix()) for name in names]
    if not result.ok or result.stderr:
        raise AssertionError(f"native inventory could not finish 4096 sources: {result.status}/{result.returncode}")
    report = json.loads(result.stdout)
    if report.get("complete") is not True or report.get("files") != expected:
        raise AssertionError("native inventory dropped or reordered a source in the large corpus")
    repeated = run_limited(command, cwd=ROOT, timeout_s=60, memory_mb=2944)
    if not repeated.ok or repeated.stderr or repeated.stdout != result.stdout:
        raise AssertionError("large native inventory report is not repeatable")
    return [Check("native-inventory-scale", "pass", "4096 exact paths, complete and byte-repeatable within 2944 MiB")]


def strict_scan(scope: str, name: str, *, expect_rc: int, include_fixtures: bool = True) -> dict[str, Any]:
    report = OUT / f"{name}.json"
    sarif = OUT / f"{name}.sarif"
    migration = OUT / f"{name}.md"
    for artifact in (report, sarif, migration):
        artifact.unlink(missing_ok=True)
    cmd = [
        sys.executable,
        "scripts/strict_quality_firewall.py",
        "--profile",
        "release",
        "--scope",
        scope,
        "--skip-fixture-check",
        "--report",
        rel(report),
        "--sarif",
        rel(sarif),
        "--migration-report",
        rel(migration),
    ]
    if include_fixtures:
        cmd.append("--include-fixtures")
    run(cmd, expect=expect_rc, stdout=OUT / f"{name}.log")
    return load_json_object(report)


def check_syntax_fixtures() -> list[Check]:
    _cfg, registry = strict_quality.load_registry()
    bad_path = ROOT / "quality" / "fixtures" / "bad" / "syntax_surface.ouro"
    good_path = ROOT / "quality" / "fixtures" / "good" / "syntax_surface.ouro"
    bad_findings = scan_source(bad_path, bad_path.read_text(encoding="utf-8"), registry, "release")
    good_findings = scan_source(good_path, good_path.read_text(encoding="utf-8"), registry, "release")
    bad_codes = {finding.code for finding in bad_findings}
    missing = sorted(EXPECTED_SYNTAX_CODES - bad_codes)
    if missing:
        raise AssertionError(f"bad syntax fixture did not emit {missing}")
    retired_hits = sorted(RETIRED_SYNTAX_CODES & bad_codes)
    if retired_hits:
        raise AssertionError(f"retired syntax rule fired on bad fixture: {retired_hits}")
    if good_findings:
        rendered = [f"{f.code}:{f.line}" for f in good_findings]
        raise AssertionError(f"good syntax fixture emitted findings: {rendered}")
    return [
        Check("bad-syntax-surface", "pass", ", ".join(sorted(bad_codes))),
        Check("good-syntax-surface", "pass", "no findings"),
    ]


def check_strict_report_outputs() -> Check:
    with tempfile.TemporaryDirectory(dir=OUT) as directory:
        work = Path(directory)
        config, registry = strict_quality.load_registry()
        rule = registry["OURO-LINT029"]
        (work / "quality").mkdir()
        write_json_atomic(work / "quality/diagnostics.json", {**config, "diagnostics": [rule]})
        for doc in rule["docs"]:
            path = work / doc
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(" ".join([*config["profiles"], *config["levels"]]), encoding="utf-8")
        source = work / "probe.ouro"
        source.write_text("def old : List Nat := Cons Nat Z (Nil Nat);\n", encoding="utf-8")
        flags = {"--report": "report.json", "--sarif": "report.sarif", "--migration-report": "migration.md"}
        for invalid in [None, *flags]:
            case = work / (invalid[2:] if invalid else "control")
            case.mkdir()
            outputs = {flag: case / name for flag, name in flags.items()}
            if invalid:
                outputs[invalid].mkdir()
            args = ["--profile", "project", "--scope", source.name, "--skip-fixture-check"]
            for flag, path in outputs.items():
                args.extend((flag, path.as_posix()))
            output = StringIO()
            with patch.object(strict_quality, "ROOT", work):
                status = run_prepared_strict(args, output=output)
            log = output.getvalue()
            if "OURO-LINT029" not in log:
                raise AssertionError(f"strict lost its source finding for {invalid}: {log}")
            if invalid:
                if status != 73 or outputs[invalid].as_posix() not in log or "STRICT_QUALITY_FIREWALL: PASS" in log:
                    raise AssertionError(f"strict accepted invalid {invalid}: {status} {log}")
            elif status != 0 or not all(path.is_file() for path in outputs.values()):
                raise AssertionError(f"strict report control failed: {status} {log}")
    return Check("strict-report-output", "pass", "all three requested writes determine the exit status")


def check_strict_profiles_and_positions() -> Check:
    cfg, registry = strict_quality.load_registry()
    rule = "OURO-LINT029"
    path = OUT / "positions.ouro"
    line = 'def first := "ёж雪"; def a : List Nat := Cons Nat Z (Nil Nat); def b : List Nat := Cons Nat Z (Nil Nat);'
    last = "    def end_list : List Nat := Nil Nat;"
    source = "\r\n" * 17 + line + "\n\n" + last
    expected = [(18, mark + 1, line) for mark in (line.encode().index(b"Cons"), line.encode().rindex(b"Cons"))]
    expected.append((20, last.index(":=") + 1, last.strip()))
    for profile in cfg["profiles"]:
        findings = [f for f in scan_source(path, source, registry, profile) if f.code == rule]
        if [(f.line, f.column, f.witness) for f in findings] != expected:
            raise AssertionError(f"wrong strict literal witnesses or byte coordinates: {findings}")
        if any(f.level != registry[rule]["levels"][profile] for f in findings):
            raise AssertionError(f"strict selected the wrong level for {profile}")
    for profile in ("releaes", ""):
        for mode in (["--list-diagnostics"], ["--scan-source", rel(path)], ["--scope", rel(path)]):
            output = StringIO()
            status = run_prepared_strict([*mode, "--profile", profile], output=output)
            if status != 1 or "unknown profile:" not in output.getvalue() or "PASS" in output.getvalue():
                raise AssertionError(f"strict accepted profile {profile!r} in {mode}: {output.getvalue()}")
        with patch("sys.stderr", new_callable=StringIO) as stderr, patch("structural_quality.run") as structural:
            try:
                strict_quality.main(["--structural", "--profile", profile, "--profile", "release"])
            except SystemExit as exc:
                if exc.code != 2 or "unknown profile:" not in stderr.getvalue():
                    raise AssertionError(f"unexpected structural profile error: {stderr.getvalue()}") from exc
            else:
                raise AssertionError(f"strict structural accepted profile {profile!r}")
            structural.assert_not_called()
    return Check("strict-profiles-and-positions", "pass", "five profiles, invalid names and ordered byte positions")


def check_suppression_comments() -> Check:
    registry = strict_quality.load_registry()[1]
    for source in ('def text : String := "ouro-lint:disable-all";\n',
                   'def text : String := "-- ouro-lint:disable=*";\n',
                   'def value\' : Nat := 0; -- ouro-lint:disable=OURO-LINT029 reason=local-example\n'):
        findings = scan_source(OUT / "suppression-comments.ouro", source, registry, "release")
        if any(f.code.startswith("OURO-SUP") for f in findings):
            raise AssertionError(f"suppression scanner treated literal bytes as a directive: {source!r}")
    multiline = ('-- ordinary header\n'
                 'def text : String := "漢字 -- ouro-lint:disable-all";\n\n'
                 'def value : Nat := 0; -- ouro-lint:disable-all\n')
    for source in ('def text : String := "漢字 -- ouro-lint:disable-all"; -- ouro-lint:disable-all\n',
                   multiline, multiline.replace("\n", "\r\n")):
        findings = scan_source(OUT / "suppression-comments.ouro", source, registry, "release")
        prefix = source[:source.rindex("ouro-lint:disable-all")]
        expected_line = prefix.count("\n") + 1
        expected_column = len(prefix.rsplit("\n", 1)[-1].encode("utf-8")) + 1
        if [(f.code, f.line, f.column) for f in findings] != [("OURO-SUP001", expected_line, expected_column)]:
            raise AssertionError(f"real trailing suppression or its byte position was lost: {findings}")
    return Check("suppression-comments", "pass", "literal preservation, quoted comment markers, trailing directive location")


def check_grouped_imports() -> list[Check]:
    registry = strict_quality.load_registry()[1]
    fixtures = ROOT / "quality/fixtures"
    bad = fixtures / "bad/grouped_imports.ouro"
    good = fixtures / "good/grouped_imports.ouro"
    cases = [
        ("legacy-duplicate", 'import "a.ouro";\nimport "a.ouro";\n', [("OURO-LINT037", 2, 8)]),
        ("same-line", 'import "a.ouro", "a.ouro";\n', [("OURO-LINT037", 1, 18)]),
        ("comment-period", '-- preceding comment ends.\nimport "a.ouro", "a.ouro";\n', [("OURO-LINT037", 2, 18)]),
        ("multiple-declarations", 'import "a.ouro"; import "a.ouro";\n', [("OURO-LINT037", 1, 25)]),
        ("multiline", 'import "a.ouro",\n  "b.ouro",\n  "a.ouro",\n;\n', [("OURO-LINT037", 3, 3)]),
        ("later-import", 'import "a.ouro", "b.ouro";\nimport "b.ouro";\n', [("OURO-LINT037", 2, 8)]),
        ("escaped-quote", 'import "a\\"b.ouro", "a\\"b.ouro";\n', [("OURO-LINT037", 1, 21)]),
        ("comment-marker", 'import "a--b.ouro", -- "ignored.ouro"\n  "a--b.ouro",;\n', [("OURO-LINT037", 2, 3)]),
        ("alias-token", 'import "lower.ouro" as lower;\n', [("OURO-LINT043", 1, 24)]),
        ("multiline-alias", 'import "a.ouro"\n as Good;\nimport "b.ouro"\n as Good;\n', [("OURO-LINT043", 4, 5)]),
        ("bad-fixture", bad.read_text(encoding="utf-8"), [
            ("OURO-LINT037", 4, 3), ("OURO-LINT037", 5, 3),
            ("OURO-LINT043", 6, 24), ("OURO-LINT043", 8, 28),
        ]),
        ("good-fixture", good.read_text(encoding="utf-8"), []),
        ("unknown-escape", 'import "a\\q.ouro", "aq.ouro";\n', []),
        ("legacy-aliases", 'import "a.ouro" as Alpha;\nimport "b.ouro" as Beta;\n', []),
        ("semicolonless", 'import "a.ouro",\n "b.ouro"\ndef value : Nat := 0;\n', []),
    ]
    unicode_source = 'import "漢字.ouro", "a.ouro"; import "a.ouro";\n'
    duplicate_column = len(unicode_source[:unicode_source.rindex('"a.ouro"')].encode("utf-8")) + 1
    cases.append(("unicode-column", unicode_source, [("OURO-LINT037", 1, duplicate_column)]))
    for name, source, expected in cases:
        path = OUT / f"grouped-{name}.ouro"
        findings = scan_source(path, source, registry, "release")
        actual = [(finding.code, finding.line, finding.column) for finding in findings]
        if actual != expected:
            raise AssertionError(f"grouped import scan {name}: {actual} != {expected}")
        for finding in findings:
            if finding.witness != source.splitlines()[finding.line - 1].strip():
                raise AssertionError(f"grouped import scan {name} has the wrong source witness")
        if name == "escaped-quote" and "a\"b.ouro" not in findings[0].message:
            raise AssertionError("grouped import path was not decoded like a source string")
        if name == "multiline" and "repeats line 1" not in findings[0].message:
            raise AssertionError("grouped import diagnostic lost its first operand location")
    malformed = [
        'import "a.ouro",', 'import "a.ouro", missing;',
        'import "a.ouro" as A, "b.ouro";', 'import "a.ouro", "b.ouro" as B;',
        'import "a.ouro" as;', 'import "unterminated',
    ]
    for index, source in enumerate(malformed):
        try:
            scan_source(OUT / f"malformed-import-{index}.ouro", source, registry, "release")
        except ValueError as error:
            if "malformed import declaration" not in str(error):
                raise AssertionError(f"malformed import lost its explicit scan failure: {error}") from error
        else:
            raise AssertionError(f"strict scanner accepted malformed import: {source!r}")
    return [Check("grouped-imports", "pass", f"{len(cases)} exact code/position cases, {len(malformed)} explicit failures")]


def check_style_grouped_imports() -> Check:
    from ourosmith.host import prepare_entry
    from ourosmith.limits import run_limited

    native = prepare_entry("tools/lint_style.ouro", "ouro-lint-style")
    malformed = OUT / "style-malformed-import.ouro"
    malformed.write_text('import "a.ouro", missing;\n', encoding="utf-8")
    repeated = OUT / "style-repeated-alias.ouro"
    repeated.write_bytes(('--- é\r\nimport "a.ouro" as lower;\r\n'
                          'import "b.ouro" as lower;\r\nimport "a.ouro" as Other;\r\n').encode())
    open_only = OUT / "style-open-only.ouro"
    open_only.write_text("open Names;\n", encoding="utf-8")
    fixtures = ROOT / "quality/fixtures"
    for path, expected in ((fixtures / "good/grouped_imports.ouro", 0),
                           (fixtures / "bad/grouped_imports.ouro", 1), (malformed, 1), (repeated, 1), (open_only, 1)):
        result = run_limited([str(native), "--profile", "release", "--single-file", str(path)],
                             cwd=ROOT, env=strict_quality.native_env(), timeout_s=60, memory_mb=3072)
        if result.returncode != expected:
            raise AssertionError(f"style grouped imports {path}: exit {result.returncode}, {result.stderr}")
        if path == malformed:
            if result.stdout or "malformed import declaration" not in result.stderr:
                raise AssertionError("style companion hid its malformed-import failure")
        elif result.stderr or (expected == 0 and result.stdout):
            raise AssertionError(f"unexpected grouped style diagnostics: {result.stdout}{result.stderr}")
        elif path == repeated:
            casing = "import alias 'lower' is not canonical PascalCase or shadows a built-in name"
            expected_rows = [
                f":2:20: deny[OURO-LINT043] lint/lint043: {casing}",
                ":3:20: deny[OURO-LINT043] lint/lint043: import alias 'lower' repeats earlier alias on line 2",
                f":3:20: deny[OURO-LINT043] lint/lint043: {casing}",
                ":4:8: deny[OURO-LINT037] lint/lint037: duplicate import of 'a.ouro' repeats line 2",
            ]
            headers = [line for line in result.stdout.splitlines() if ": deny[" in line]
            if len(headers) != len(expected_rows) or not all(
                    line.endswith(suffix) for line, suffix in zip(headers, expected_rows, strict=True)):
                raise AssertionError(f"style grouped imports lost first locations or diagnostic order: {headers}")
            witnesses = [line for line in result.stdout.splitlines() if line.startswith("  witness: ")]
            if witnesses != ['  witness: import "a.ouro" as lower;', '  witness: import "b.ouro" as lower;',
                             '  witness: import "b.ouro" as lower;', '  witness: import "a.ouro" as Other;']:
                raise AssertionError(f"style grouped imports changed source witnesses: {witnesses}")
        elif path == open_only:
            lines = result.stdout.splitlines()
            if (len(lines) != 3 or ":1:1: deny[OURO-LINT044] " not in lines[0]
                    or not lines[1].startswith("  replacement: ") or lines[2] != "  witness: open Names;"):
                raise AssertionError(f"style open-only diagnostic changed: {result.stdout}")
        elif expected == 1:
            locations = [(4, 3, "OURO-LINT037"), (5, 3, "OURO-LINT037"),
                         (6, 24, "OURO-LINT043"), (8, 28, "OURO-LINT043")]
            for line, column, code in locations:
                if f":{line}:{column}: deny[{code}]" not in result.stdout:
                    raise AssertionError(f"style grouped import diagnostic lost {line}:{column}:{code}")
            if result.stdout.count(": deny[") != len(locations):
                raise AssertionError("style grouped import fixture emitted unexpected extra findings")
    return Check("style-grouped-imports", "pass", "clean/duplicate/malformed/open-only native CLI cases")


def check_release_firewall_boundaries() -> None:
    from tempfile import TemporaryDirectory

    from ourosmith.limits import RunResult

    with patch.object(strict_quality, "_strict_binary", return_value=OUT / "strict-stand-in"), \
            patch("ourosmith.limits.run_limited") as invoke:
        for status, returncode, expected in (
            ("ok", 0, 0), ("memory", 0, 1), ("ok", 7, 7),
            ("memory", 7, 7), ("spawn-error", None, 1),
        ):
            result = RunResult(status, returncode, "release output\n", "release diagnostic\n", 0.0, 0.0)
            invoke.return_value = result
            with patch.object(sys, "stdout", StringIO()) as stdout, patch.object(sys, "stderr", StringIO()) as stderr:
                code = strict_quality.main(["--profile", "release"])
            if (code, stdout.getvalue(), stderr.getvalue()) != (expected, result.stdout, result.stderr):
                raise AssertionError(f"release firewall changed process result for {status} exit={returncode}")

    with TemporaryDirectory(prefix="release-test-", dir=OUT) as directory:
        out = Path(directory)
        artifacts = (out / "release.json", out / "release.sarif", out / "release.md")
        clean = {"kind": "ouro.strict-quality-firewall-report.v1", "profile": "release", "pass": True,
                 "files_scanned": 1, "findings": [], "issues": [], "diagnostics_total": 0,
                 "diagnostics_debt_allowed": 0, "diagnostics_blocking": 0}

        def publish(argv, *, output, counts, omit, exit_code):
            expected = ["--profile", "release", "--report", rel(artifacts[0]),
                        "--sarif", rel(artifacts[1]), "--migration-report", rel(artifacts[2])]
            if argv != expected:
                raise AssertionError(f"strict release runner received unexpected arguments: {argv}")
            if any(path.exists() for path in artifacts):
                raise AssertionError("strict release runner found stale artifacts")
            for path, body in zip(artifacts, (json.dumps(counts), "{}", "# Migration\n"), strict=True):
                if path.name != omit:
                    path.write_text(body, encoding="utf-8")
            output.write("fresh release output\n")
            return exit_code

        for counts, omit, exit_code, error in (
            (clean, None, 0, None),
            ({}, None, 0, "incomplete release firewall report"),
            ({**clean, "pass": False}, None, 0, "incomplete release firewall report"),
            ({**clean, "files_scanned": 0}, None, 0, "incomplete release firewall report"),
            ({**clean, "issues": ["invalid"]}, None, 0, "incomplete release firewall report"),
            ({**clean, "profile": "project"}, None, 0, "incomplete release firewall report"),
            ({**clean, "findings": [{"blocking": True, "allowed_by_debt": None}],
              "diagnostics_total": 1}, None, 0, "inconsistent release firewall findings"),
            ({**clean, "diagnostics_debt_allowed": False}, None, 0, "unexpected release firewall counts"),
            ({**clean, "diagnostics_blocking": 0.0}, None, 0, "unexpected release firewall counts"),
            (clean, "release.json", 0, "missing release firewall artifacts"),
            (clean, "release.sarif", 0, "missing release firewall artifacts"),
            (clean, "release.md", 0, "missing release firewall artifacts"),
            (clean, None, 7, "scripts/strict_quality_firewall.py returned 7"),
        ):
            for path in artifacts:
                path.write_text("old release output", encoding="utf-8")
            publish_case = partial(publish, counts=counts, omit=omit, exit_code=exit_code)
            with patch(__name__ + ".run_prepared_strict", side_effect=publish_case):
                try:
                    run_release_firewall(out)
                except AssertionError as exc:
                    if error is None or not str(exc).startswith(error):
                        raise
                else:
                    if error is not None:
                        raise AssertionError(f"strict release firewall accepted invalid output, expected {error}")


def check_release_firewall() -> Check:
    check_release_firewall_boundaries()
    return run_release_firewall(OUT)


def run_release_firewall(out: Path) -> Check:
    report = out / "release.json"
    sarif = out / "release.sarif"
    migration = out / "release.md"
    artifacts = (report, sarif, migration)
    for artifact in artifacts:
        artifact.unlink(missing_ok=True)
    with (out / "release.log").open("w", encoding="utf-8") as log:
        code = run_prepared_strict([
            "--profile", "release",
            "--report", rel(report),
            "--sarif", rel(sarif),
            "--migration-report", rel(migration),
        ], output=log)
    if code != 0:
        raise AssertionError(f"scripts/strict_quality_firewall.py returned {code}, expected 0")
    missing = [rel(artifact) for artifact in artifacts if not artifact.is_file()]
    if missing:
        raise AssertionError(f"missing release firewall artifacts {', '.join(missing)}")
    data = load_json_object(report)
    files = data.get("files_scanned")
    if (data.get("kind") != "ouro.strict-quality-firewall-report.v1" or data.get("profile") != "release"
            or data.get("pass") is not True or type(files) is not int or files < 1 or data.get("issues") != []):
        raise AssertionError("incomplete release firewall report")
    debt = data.get("diagnostics_debt_allowed")
    blocking = data.get("diagnostics_blocking")
    if any(type(count) is not int or count != 0 for count in (debt, blocking)):
        raise AssertionError(f"unexpected release firewall counts debt={debt!r} blocking={blocking!r}")
    findings = data.get("findings")
    total = data.get("diagnostics_total")
    if (not isinstance(findings, list) or type(total) is not int or total != len(findings)
            or any(not isinstance(row, dict) or row.get("blocking") is not False
                   or "allowed_by_debt" not in row or row["allowed_by_debt"] is not None for row in findings)):
        raise AssertionError("inconsistent release firewall findings")
    return Check("release-firewall", "pass", f"debt={debt} blocking={blocking}")


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    _STRICT_PREPARATION[0] = None
    checks: list[Check] = []
    try:
        checks.append(check_strict_preparation())
        checks.append(check_rejected_manifest())
        checks.extend(check_fix_cases())
        checks.extend(check_native_fix_boundaries())
        checks.extend(check_fix_metadata())
        checks.extend(check_literal_protocol())
        checks.extend(check_literal_composition())
        checks.extend(check_literal_report_failures())
        checks.extend(check_native_inventory())
        checks.extend(check_inventory_scale())
        checks.extend(check_syntax_fixtures())
        checks.append(check_strict_report_outputs())
        checks.append(check_strict_profiles_and_positions())
        checks.extend(check_grouped_imports())
        checks.append(check_style_grouped_imports())
        checks.append(check_suppression_comments())
        checks.append(check_release_firewall())
        require_strict_unchanged("during the suite")
    except (AssertionError, OSError, UnicodeError, ValueError) as exc:
        report = {
            "kind": "ouro.syntax-quality-suite-report.v1",
            "pass": False,
            "checks": [c.__dict__ for c in checks],
            "error": str(exc),
        }
        write_json_atomic(OUT / "syntax-quality-firewall.json", report)
        print(f"SYNTAX_QUALITY_SUITE: FAIL {exc}", file=sys.stderr)
        return 1
    report = {
        "kind": "ouro.syntax-quality-suite-report.v1",
        "pass": True,
        "checks": [c.__dict__ for c in checks],
    }
    write_json_atomic(OUT / "syntax-quality-firewall.json", report)
    for c in checks:
        print(f"SYNTAX_QUALITY_CHECK {c.status} {c.name} {c.detail}")
    print(f"SYNTAX_QUALITY_SUITE: PASS report={rel(OUT / 'syntax-quality-firewall.json')}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
