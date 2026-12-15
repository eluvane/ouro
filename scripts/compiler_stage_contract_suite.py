#!/usr/bin/env python3
"""Check trusted compiler inputs and checked emission."""
from __future__ import annotations

import argparse
import os
import re
import subprocess
import tempfile
from pathlib import Path

from frontend_regen import ROOT, collect_units, ouro1_cmd
from repo_support import configure_native_stack


CASES = (
    (
        "snapshot-private-constructor",
        95,
        "",
        'import "../../tools/collect_core.ouro" as Capture;\n'
        'def forged : Capture.CollectSnapshot := Capture.MkCollectSnapshot "." [];\n',
    ),
    (
        "references-require-prepared-index",
        41,
        "wrong_index",
        'import "../../tools/analyze/families.ouro", "../../tools/analyze/model_types.ouro";\n'
        'def wrong_index (decls : List ADecl) : List ARef := refs_for_file_indexed 0 [] decls;\n',
    ),
    (
        "formatting-requires-convergence",
        41,
        "unchecked_format",
        'import "../../tools/fix/pipeline.ouro";\n'
        'def unchecked_format (outcome : FxOutcome) : Either FxPrepareError FxOutcome :=\n'
        '  fx_format_converged outcome;\n',
    ),
    (
        "certification-requires-lexed-source",
        41,
        "unchecked_transaction",
        'import "../../tools/fix/proof.ouro";\n'
        'def unchecked_transaction (source : String) (edits : List FxEdit)\n'
        '    : Either FxPlanError FxTransactionProof := fx_certify_lexed_transaction source edits;\n',
    ),
    (
        "native-recheck-private-constructor",
        95,
        "",
        'import "../../compiler/native/lower.ouro" as Replay;\n'
        'import "../../compiler/checked_program.ouro" as Program;\n'
        'def forged (input : Program.CheckedProgram) : Replay.NativeRecheckedProgram :=\n'
        '  Replay.MkNativeRecheckedProgram 500 input;\n',
    ),
)

IMMUTABLE_INDEX_CASES = (
    ("immutable-index-private-constructor", 95, "",
     "tests/native_managed/reject/source_immutable_index_constructor.ouro"),
    ("indexed-view-private-constructor", 95, "",
     "tests/native_managed/reject/source_immutable_index_view_constructor.ouro"),
    ("immutable-index-extent-mismatch", 41, "read_with_wrong_extent",
     "tests/native_managed/reject/source_immutable_index_extent.ouro"),
)

BOUNDED_NAT_CASES = (
    ("bounded-nat-private-constructor", 95, "",
     "tests/native_managed/reject/source_bounded_nat_constructor.ouro"),
    ("bounded-nat-domain-mismatch", 41, "add_bytes_and_pixels",
     "tests/native_managed/reject/source_bounded_nat_domain.ouro"),
    ("bounded-nat-limit-mismatch", 41, "add_different_byte_limits",
     "tests/native_managed/reject/source_bounded_nat_limit.ouro"),
)

CHECKED_BYTES_CASES = (
    ("byte-cursor-private-constructor", 95, "",
     "tests/native_managed/reject/source_byte_cursor_constructor.ouro"),
    ("indexed-bytes-private-constructor", 95, "",
     "tests/native_managed/reject/source_indexed_bytes_constructor.ouro"),
    ("indexed-bytes-extent-mismatch", 41, "retag_byte_extent",
     "tests/native_managed/reject/source_indexed_bytes_extent.ouro"),
    ("byte-view-private-owner", 95, "",
     "tests/native_managed/reject/source_byte_view_owner.ouro"),
    ("indexed-byte-view-private-constructor", 95, "",
     "tests/native_managed/reject/source_indexed_byte_view_constructor.ouro"),
    ("indexed-byte-view-extent-mismatch", 41, "retag_view_extent",
     "tests/native_managed/reject/source_indexed_byte_view_extent.ouro"),
)

NUMERIC_LITERAL_CASES = (
    ("u8-positive-overflow", 2, "invalid_byte",
     "tests/native_managed/reject_literal_unsigned_overflow.ouro"),
    ("i8-negative-overflow", 2, "invalid_temperature",
     "tests/native_managed/reject_literal_signed_underflow.ouro"),
    ("unregistered-literal-type", 41, "invalid_byte",
     "tests/native_managed/reject_literal_nominal_type.ouro"),
)

OPERATOR_AND_RANGE_CASES = (
    ("mixed-word-width", 41, "mixed_sum", "tests/native_managed/reject_operator_width.ouro"),
    ("unchecked-division", 41, "unchecked_quotient", "tests/native_managed/reject_operator_unchecked_division.ouro"),
    ("packed-array-extent", 41, "invalid_extent", "tests/native_managed/reject_static_array_extent.ouro"),
    ("for-bound", 41, "bad_bound", "tests/language_ergonomics/reject_for_bound.ouro"),
    ("for-update", 41, "bad_update", "tests/language_ergonomics/reject_for_update.ouro"),
    ("array-update", 41, "bad_element", "tests/language_ergonomics/reject_array_update.ouro"),
    ("logical-rhs", 41, "bad_boolean", "tests/language_ergonomics/reject_short_circuit.ouro"),
)


def check_cases(compiler: Path) -> None:
    output = ROOT / "_build"
    output.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="compiler-stage-contracts-", dir=output) as temporary:
        cases = []
        for name, code, declaration, source in CASES:
            fixture = Path(temporary) / f"{name}.ouro"
            fixture.write_text(source, encoding="utf-8")
            cases.append((name, code, declaration, fixture.relative_to(ROOT).as_posix()))
        for name, code, declaration, entry in (
            *cases, *IMMUTABLE_INDEX_CASES, *BOUNDED_NAT_CASES, *CHECKED_BYTES_CASES, *NUMERIC_LITERAL_CASES,
            *OPERATOR_AND_RANGE_CASES,
        ):
            command = [*ouro1_cmd(compiler), "check", entry, "60000"]
            for unit in collect_units(entry):
                command.extend(("--unit", unit))
            result = subprocess.run(command, cwd=ROOT, capture_output=True, text=True, timeout=300)
            marker = f"ouro1: CErr code={code} "
            diagnostic = "OURO-NUM-001: numeric literal does not fit the expected type" if code == 2 else "type mismatch"
            if (result.returncode != 1 or marker not in result.stderr
                    or (declaration and f"{diagnostic} in {declaration}" not in result.stderr)):
                raise SystemExit(
                    f"COMPILER_STAGE_CONTRACTS: FAIL {name} wanted compiler error {code}\n"
                    f"{result.stdout}{result.stderr}"
                )
            print(f"COMPILER_STAGE_CONTRACTS: OK {name} code={code}", flush=True)


def read_c_exports(source: bytes) -> tuple[bytes, list[tuple[bytes, bytes]]]:
    bodies, marker, table = source.partition(b"int ouro_export_count(void){return ")
    count = re.match(rb"(\d+);\}", table)
    names = re.findall(rb'case (\d+): return "([^"\n]+)";', table)
    values = re.findall(rb"case (\d+): return (ouro_g\d+)\(\);", table)
    if not marker or count is None or len(names) != int(count[1]) or len(names) != len(values):
        raise AssertionError("invalid emitted C export table")
    rows = []
    for index, ((name_slot, name), (value_slot, symbol)) in enumerate(zip(names, values, strict=True)):
        if int(name_slot) != index or int(value_slot) != index:
            raise AssertionError("emitted export name and value slots differ")
        rows.append((name, symbol))
    return bodies, rows


def check_browser_export_dispatch(compiler: Path) -> None:
    output = ROOT / "_build"
    output.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="compiler-browser-exports-", dir=output) as temporary:
        source = Path(temporary) / "library.ouro"
        entry = source.relative_to(ROOT).as_posix()
        source.write_text(
            "inductive Flag : Type := | Off : Flag | On : Flag;\n"
            "def ouro_browser_typed_entry_1 (value : Flag) : Flag := value;\n"
            "def unused : Flag := Off;\n"
            "def ouro_browser_typed_entry (value : Flag) : Flag := value;\n",
            encoding="utf-8",
        )
        command = [*ouro1_cmd(compiler), "check", entry, "60000", "--emit-c", "--unit", entry]
        count_env = "OURO_EMIT_BROWSER_ENTRY_COUNT"
        browser_env = "OURO_EMIT_BROWSER_U64"
        clean_env = {key: value for key, value in os.environ.items() if not key.upper().startswith("OURO_EMIT_")}

        def emit(*, browser: bool = True, count: int | None = None) -> subprocess.CompletedProcess[bytes]:
            env = clean_env.copy()
            if browser:
                env[browser_env] = "1"
            if count is not None:
                env[count_env] = str(count)
            return subprocess.run(command, cwd=ROOT, env=env, capture_output=True, timeout=20)

        ordinary = emit(browser=False)
        full = emit()
        ordinary.check_returncode()
        full.check_returncode()
        bodies, rows = read_c_exports(full.stdout)
        if read_c_exports(ordinary.stdout)[1] != rows or [name for name, _ in rows] != [
            b"ouro_browser_typed_entry_1", b"unused", b"ouro_browser_typed_entry",
        ]:
            raise AssertionError("ordinary and unfiltered browser emission must preserve all export rows")
        expected = (rows[2], rows[0])
        for count in (1, 2):
            filtered = emit(count=count)
            filtered.check_returncode()
            if read_c_exports(filtered.stdout) != (bodies, list(expected[:count])):
                raise AssertionError(f"filtering {count} browser entries changed their symbols or emitted bodies")

        missing = emit(count=3)
        if (missing.returncode != 1 or missing.stdout != bodies
                or b"missing checked browser entry ouro_browser_typed_entry_2" not in missing.stderr):
            raise AssertionError(f"missing browser entry did not fail emission: {missing.stderr!r}")
        outside_browser = emit(browser=False, count=1)
        if outside_browser.returncode != 2 or outside_browser.stdout or count_env.encode() not in outside_browser.stderr:
            raise AssertionError(f"browser export filtering was accepted outside browser mode: {outside_browser.stderr!r}")

        with source.open("a", encoding="utf-8") as text:
            text.write("def invalid_unused : Flag := Type;\n")
        for count in (None, 1):
            invalid = emit(count=count)
            if invalid.returncode != 1 or invalid.stdout or b"type mismatch in invalid_unused" not in invalid.stderr:
                raise AssertionError(f"unchecked unused definition was accepted: {invalid.stderr!r}")
    print("COMPILER_STAGE_CONTRACTS: OK browser-export-dispatch", flush=True)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--compiler", required=True, type=Path)
    args = parser.parse_args()
    configure_native_stack()
    compiler = args.compiler.resolve()
    check_cases(compiler)
    check_browser_export_dispatch(compiler)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
