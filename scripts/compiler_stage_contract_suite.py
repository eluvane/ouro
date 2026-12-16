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
from ouro_build import cc_invocation, choose_cc, load_config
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
        'def wrong_index (decls : List ADecl) : List ARef := refs_for_file_indexed 0 [] [] decls;\n',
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


def check_record_unit_order(compiler: Path) -> None:
    with tempfile.TemporaryDirectory(prefix="record-owners-", dir=ROOT / "_build") as temporary:
        work = Path(temporary)
        (work / "a.ouro").write_text(
            "inductive Bit : Type := | On : Bit; record State : Type where x : Bit; end;\n", encoding="utf-8")
        (work / "b.ouro").write_text(
            "inductive Color : Type := | Red : Color; record State : Type where x : Color; end;\n", encoding="utf-8")
        entry = work / "main.ouro"
        relative = entry.relative_to(ROOT).as_posix()
        imports = 'import "a.ouro" as A; import "b.ouro" as B;\n'
        entry.write_text(imports, encoding="utf-8")
        collected = collect_units(relative)
        for body, expected in (
            ("def a : A.State := {x := A.On}; def b : B.State := {x := B.Red}; "
             "def left : A.Bit := a.x; def right : B.Color := b.x;", 0),
            ("def wrong (b : B.State) : A.Bit := A.State_x b;", 41),
        ):
            entry.write_text(imports + body + "\n", encoding="utf-8")
            for order in (collected, list(reversed(collected))):
                command = [*ouro1_cmd(compiler), "check", relative, "12000"]
                for unit in order:
                    command.extend(("--unit", unit))
                result = subprocess.run(command, cwd=ROOT, capture_output=True, text=True, timeout=30)
                passed = (result.returncode == 1 and f"CErr code={expected} " in result.stderr
                          if expected else result.returncode == 0 and result.stdout.strip() == "CHECK_OK")
                if not passed:
                    raise AssertionError(f"record owners ({order[0]} first): {result.stdout}{result.stderr}")
    print("COMPILER_STAGE_CONTRACTS: OK record-unit-order", flush=True)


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


def check_runtime_shim_identity(compiler: Path) -> None:
    entry = "tests/c_host_shim_identity.ouro"
    env = {key: value for key, value in os.environ.items() if not key.upper().startswith("OURO_EMIT_")}
    command = [*ouro1_cmd(compiler), "check", entry, "6000", "--emit-c", "--unit", entry]
    emitted = subprocess.run(command, cwd=ROOT, env={**env, "OURO_EMIT_IO_SHIMS": "1"},
                             capture_output=True, timeout=20, check=True)
    observer = """
#include "ouro_rt.h"
#include <string.h>

int ouro_export_count(void);
const char *ouro_export_name(int i);
ouro_v *ouro_export_value(int i);

int main(int argc, char **argv)
{
    uint64_t value;
    for (int i = 0; argc == 2 && i < ouro_export_count(); i++) {
        if (strcmp(ouro_export_name(i), argv[1]) == 0)
            return ouro_nat_to_u64(ouro_export_value(i), &value) && value == 3 ? 0 : 1;
    }
    return 2;
}
"""
    output = ROOT / "_build"
    output.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="c-shim-identity-", dir=output) as temporary:
        directory = Path(temporary)
        exe = link_c_program(directory, emitted.stdout, observer)
        subprocess.run([exe, "checked_call"], cwd=directory, check=True, timeout=10)
        for export, axiom in (("ordinary_call", "other_length"), ("length_call", "prim_string_length"),
                              ("pure_call", "io_pure"), ("bind_call", "io_bind")):
            result = subprocess.run([exe, export], cwd=directory, capture_output=True, text=True, timeout=10)
            if result.returncode != 70 or result.stdout or f"global {axiom} has no runtime value" not in result.stderr:
                raise AssertionError(f"{export}: expected rejection of {axiom}, got {result.returncode} {result.stderr!r}")
    print("COMPILER_STAGE_CONTRACTS: OK runtime-shim-identity", flush=True)


def check_c_literals_and_export_names(compiler: Path) -> None:
    prefix = "q" * 255
    names = [prefix[:-1], prefix, prefix + "a", prefix + "b", prefix + "ab"]
    trigraphs = " ".join("??" + end for end in "=/'()!<>-")
    literal = trigraphs + r'\u{0}7\"\\9??/'
    expected = (trigraphs + '\x007"\\9??/').encode()
    observer = r"""
#include "ouro_rt.h"

int ouro_export_count(void);
const char *ouro_export_name(int i);
ouro_v *ouro_export_value(int i);

int main(void)
{
    for (int i = 0; i < ouro_export_count(); i++) {
        ouro_v *value = ouro_export_value(i);
        unsigned long number;
        printf("%s ", ouro_export_name(i));
        if (value && value->tag == OURO_TAG_STR && value->u.s && value->n >= 0) {
            for (int j = 0; j < value->n; j++)
                printf("%02x", (unsigned)(unsigned char)value->u.s[j]);
        } else if (ouro_nat_to_ulong(value, &number)) {
            printf("%lu", number);
        } else {
            return 1;
        }
        putchar('\n');
    }
    return 0;
}
"""
    output = ROOT / "_build"
    output.mkdir(exist_ok=True)
    env = {key: value for key, value in os.environ.items() if not key.upper().startswith("OURO_EMIT_")}
    rows = [f"{name} {i}".encode() for i, name in enumerate(names, 1)] + [b"text " + expected.hex().encode()]
    with tempfile.TemporaryDirectory(prefix="c-literal-export-", dir=output) as temporary:
        directory = Path(temporary)
        source = directory / "library.ouro"
        declarations = [f"def {name} : Nat := {i};" for i, name in enumerate(names, 1)]
        source.write_text("\n".join(["inductive Nat : Type := | Z : Nat | S : Nat -> Nat;",
                                     'intrinsic String : Type := "ouro.string";', *declarations,
                                     f'def text : String := "{literal}";', ""]), encoding="utf-8")
        entry = source.relative_to(ROOT).as_posix()
        command = [*ouro1_cmd(compiler), "check", entry, "60000", "--emit-c", "--unit", entry]
        for mode in ({}, {"OURO_EMIT_IO_SHIMS": "1"}, {"OURO_EMIT_BROWSER_U64": "1"}):
            emitted = subprocess.run(command, cwd=ROOT, env={**env, **mode}, capture_output=True, check=True, timeout=30)
            executable = link_c_program(directory, emitted.stdout, observer, "-Werror=trigraphs")
            result = subprocess.run([executable], cwd=directory, capture_output=True, check=True, timeout=10)
            if result.stdout.splitlines() != rows:
                raise AssertionError(f"exported C name or value differs in {mode}: {result.stdout!r}")
    print("COMPILER_STAGE_CONTRACTS: OK c-literals-and-export-names", flush=True)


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


def link_c_program(directory: Path, source: bytes, observer: str, *extra_cflags: str) -> Path:
    generated = directory / "program.c"
    harness = directory / "observer.c"
    executable = directory / ("observe.exe" if os.name == "nt" else "observe")
    generated.write_bytes(source)
    harness.write_text(observer, encoding="utf-8")
    cc = cc_invocation(choose_cc(load_config(argparse.Namespace())))
    runtime = ROOT / "runtime"
    subprocess.run([*cc, "-O0", "-std=c99", *extra_cflags, "-I", str(runtime), "-o", str(executable),
                    str(generated), str(harness), str(runtime / "ouro_rt.c"), str(runtime / "ouro_io.c")],
                   cwd=directory, check=True, timeout=60)
    return executable


def check_fast_homonyms(compiler: Path) -> None:
    host_names = ("add", "eqNat", "sub", "compareNat", "memNat", "append", "length", "reverse",
                  "mul", "nth", "xor32", "and32", "or32", "not32", "shl32", "shr32", "rotr32", "add32")
    with tempfile.TemporaryDirectory(prefix="compiler-fast-homonyms-", dir=ROOT / "_build") as temporary:
        work = Path(temporary)
        types = work / "types.ouro"
        types.write_text("inductive Nat : Type := | Z : Nat | S : Nat -> Nat;\n"
                         "inductive Eq (A : Type) (x : A) : A -> Type := | refl : Eq A x x;\n",
                         encoding="utf-8")
        provider = work / "provider.ouro"
        provider.write_text('import "types.ouro";\nprivate def add32 (a b c : Nat) : Nat := c;\n'
                            'def imported : Nat := add32 19 2 3;\n', encoding="utf-8")
        entry = work / "root.ouro"
        declarations = ['import "types.ouro";', 'import "provider.ouro" as Lib;',
                        'def first (x y : Nat) : Nat := x;']
        expected = {}
        for i, name in enumerate(host_names):
            declarations.extend((f"def {name} (x y : Nat) : Nat := x;",
                                 f"def raw_{name} : Nat := {name} {i + 2} 7;",
                                 f"def renamed_{name} : Nat := first {i + 2} 7;",
                                 f"def case_{name} : Nat := match raw_{name} with | Z => Z | S k => k end;"))
            expected[f"raw_{name}"] = i + 2
            expected[f"renamed_{name}"] = i + 2
            expected[f"case_{name}"] = i + 1
        declarations.extend(("static def computed : Nat := add32 2 3;",
                             "def ordinary : Nat := add32 2 3;",
                             "def swapped : Nat := add32 3 2;",
                             "def same : Eq Nat computed ordinary := refl Nat 2;",
                             "def partial : Nat -> Nat := add32 4;",
                             "def applied : Nat := partial 8;",
                             "def local : Nat := let add32 (n : Nat) : Nat := n in add32 11;",
                             "def from_provider : Nat := Lib.imported;"))
        expected.update(computed=2, ordinary=2, swapped=3, applied=4, local=11, from_provider=3)
        entry.write_text("\n".join(declarations) + "\n", encoding="utf-8")
        command = [*ouro1_cmd(compiler), "check", entry.relative_to(ROOT).as_posix(), "16000", "--emit-c"]
        for unit in (types, provider, entry):
            command.extend(("--unit", unit.relative_to(ROOT).as_posix()))
        env = {k: v for k, v in os.environ.items() if not k.startswith("OURO_EMIT_")}
        outputs = set()
        for mode in ({}, {"OURO_EMIT_IO_SHIMS": "1"}, {"OURO_EMIT_SCOPED_ARITHMETIC": "1"}):
            emitted = subprocess.run(command, cwd=ROOT, env={**env, **mode}, capture_output=True, timeout=30)
            if emitted.returncode:
                raise AssertionError(f"fast-homonyms emission {mode}: {emitted.stderr.decode(errors='replace')}")
            outputs.add(emitted.stdout)
        observer = r'''#include "ouro_rt.h"
#include <inttypes.h>
#include <stdio.h>
#include <string.h>
int ouro_export_count(void);
const char *ouro_export_name(int i);
ouro_v *ouro_export_value(int i);
int main(int argc, char **argv)
{
    for (int i = 1; i < argc; ++i) {
        int j = 0;
        uint64_t value;
        while (j < ouro_export_count() && strcmp(argv[i], ouro_export_name(j))) ++j;
        if (j == ouro_export_count() || !ouro_nat_to_u64(ouro_export_value(j), &value)) {
            fprintf(stderr, "%s: expected an exported Nat\n", argv[i]);
            return 1;
        }
        printf("%" PRIu64 "\n", value);
    }
    return 0;
}
'''
        for source in sorted(outputs):
            exe = link_c_program(work, source, observer)
            result = subprocess.run([str(exe), *expected], cwd=work, capture_output=True, text=True, timeout=15)
            actuals = result.stdout.splitlines()
            for name, actual in zip(expected, actuals, strict=False):
                if str(expected[name]) != actual:
                    raise AssertionError(f"{name}: expected {expected[name]}, got {actual}")
            if result.returncode or len(actuals) != len(expected):
                raise AssertionError(f"fast-homonyms: exit {result.returncode}, read {len(actuals)} exports: {result.stderr}")
    print("COMPILER_STAGE_CONTRACTS: OK fast-homonyms", flush=True)


def check_type_family_erasure(compiler: Path) -> None:
    entry = "tests/c_type_family_erasure.ouro"
    command = [*ouro1_cmd(compiler), "check", entry, "12000", "--emit-c"]
    for unit in collect_units(entry):
        command.extend(("--unit", unit))
    emitted = subprocess.run(command, cwd=ROOT, capture_output=True, check=True, timeout=30)
    observer = """
#include "ouro_rt.h"
#include <stdio.h>
#include <string.h>

int ouro_export_count(void);
const char *ouro_export_name(int i);
ouro_v *ouro_export_value(int i);

static ouro_v *lookup(const char *name) {
    for (int i = 0; i < ouro_export_count(); ++i)
        if (strcmp(ouro_export_name(i), name) == 0) return ouro_export_value(i);
    return NULL;
}

int main(int argc, char **argv) {
    ouro_v *observe = lookup("observe_family");
    if (!observe) return 2;
    for (int i = 1; i < argc; ++i) {
        ouro_v *function = lookup(argv[i]);
        if (!function) return 2;
        for (unsigned long n = 0; n < 8; ++n) {
            uint64_t raw, matched;
            ouro_v *result = ouro_apply(function, ouro_nat(n));
            if (!ouro_nat_to_u64(result, &raw) || raw != n ||
                !ouro_nat_to_u64(ouro_apply(observe, result), &matched) || matched != n) {
                fprintf(stderr, "%s(%lu) did not return the checked Nat\\n", argv[i], n);
                return 1;
            }
        }
    }
    return 0;
}
"""
    cases = ("named_family", "inline_family", "local_family", "eta_family", "alias_domain",
             "forwarded_family", "partial_family", "applied_family", "named_field", "lambda_field",
             "partial_field", "eliminate_family", "eliminate_lambda", "runtime_function")
    with tempfile.TemporaryDirectory(prefix="c-family-arity-", dir=ROOT / "_build") as temporary:
        directory = Path(temporary)
        executable = link_c_program(directory, emitted.stdout, observer)
        subprocess.run([executable, *cases], cwd=directory, check=True, timeout=10)
        source = directory / "polymorphic.ouro"
        entry = source.relative_to(ROOT).as_posix()
        command = [*ouro1_cmd(compiler), "check", entry, "12000", "--unit", entry]
        for definition in (
            "def result : Nat := keep (Nat -> Type) Family 2;",
            "def partial : (Nat -> Type) -> Nat -> Nat := keep (Nat -> Type);",
        ):
            source.write_text(
                "inductive Nat : Type := | Z : Nat | S : Nat -> Nat;\n"
                "def Family (n : Nat) : Type := Nat;\n"
                "def keep (T : Type1) (p : T) (n : Nat) : Nat := n;\n"
                f"{definition}\n", encoding="utf-8",
            )
            checked = subprocess.run(command, cwd=ROOT, capture_output=True, check=True, timeout=15)
            if checked.stdout.strip() != b"CHECK_OK":
                raise AssertionError(f"source check failed for polymorphic family: {checked.stdout!r}")
            rejected = subprocess.run([*command, "--emit-c"], cwd=ROOT, capture_output=True, timeout=15)
            if rejected.returncode == 0 or b"CErr code=50 det=2" not in rejected.stderr:
                raise AssertionError(f"expected a runtime slot at argument 2: {rejected.stderr!r}")
    print("COMPILER_STAGE_CONTRACTS: OK type-family-erasure", flush=True)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--compiler", required=True, type=Path)
    args = parser.parse_args()
    configure_native_stack()
    compiler = args.compiler.resolve()
    check_runtime_shim_identity(compiler)
    check_cases(compiler)
    check_record_unit_order(compiler)
    check_type_family_erasure(compiler)
    check_browser_export_dispatch(compiler)
    check_c_literals_and_export_names(compiler)
    check_fast_homonyms(compiler)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
