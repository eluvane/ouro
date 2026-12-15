#!/usr/bin/env python3
"""Exercise real parser/checker/fmt/fix entry points for ergonomic syntax."""
from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
import tempfile
from itertools import product
from pathlib import Path

from ourosmith.ergonomics_inputs import (
    LINT_DIAGNOSTICS, ROOT, import_cases, load_cases, render, support_source,
)


def match_binding_proofs(directory, check):
    directory.mkdir()
    fixture = ROOT / "tests/language_ergonomics/multimatch_bindings.ouro"
    path = os.path.relpath(fixture, directory).replace(os.sep, "/")
    types = os.path.relpath(ROOT / "std/types.ouro", directory).replace(os.sep, "/")
    imports = f'import "{types}";\nimport "{path}";\n'
    flags = {False: "False", True: "True"}
    positive = []
    negative = []
    for x, b, z in product(flags, repeat=3):
        box = f"(BindingPack {flags[x]}) {flags[b]} {flags[z]}"
        pair = f"(BindingTwo {flags[x]} {flags[z]}) {flags[b]}"
        selected = z if b else x
        for name, args, expected in (
            ("binding_subject", box, b), ("binding_subject_renamed", box, b),
            ("binding_row_scope", box, selected), ("binding_row_scope_renamed", box, selected),
            ("binding_inner_let", box, x), ("binding_inner_let_renamed", box, x),
            ("binding_fields", pair, selected), ("binding_fields_reverse_rows", pair, selected),
            ("binding_fields_renamed", pair, selected), ("binding_fields_reverse_columns", pair, selected),
        ):
            number = len(positive)
            for answer, cases in ((expected, positive), (not expected, negative)):
                value = flags[answer]
                cases.append(f"def proof_{number} : BindingEqual Bool ({name} {args}) {value} := BindingRefl Bool {value};\n")
    accepted = directory / "accepted.ouro"
    accepted.write_text(imports + "".join(positive), encoding="utf-8")
    check(accepted, True)
    for number, witness in enumerate(negative):
        rejected = directory / f"opposite_{number}.ouro"
        rejected.write_text(imports + witness, encoding="utf-8")
        check(rejected, False)


def assert_lint(result, path, expected):
    if result.returncode != (1 if expected else 0) or result.stderr:
        raise AssertionError(f"unexpected lint status/stderr: {path}\n{result.stdout}{result.stderr}")
    actual = []
    prefix = re.escape(path.as_posix()) + r":[1-9][0-9]*:[1-9][0-9]*: warning\[(OURO-LINT[0-9]+)\] (.+)"
    for line in result.stdout.splitlines():
        diagnostic = re.fullmatch(prefix, line)
        if diagnostic is None or LINT_DIAGNOSTICS.get(diagnostic[1]) != diagnostic[2]:
            raise AssertionError(f"unexpected lint diagnostic: {path}\n{line}")
        actual.append(diagnostic[1])
    if actual != expected:
        raise AssertionError(f"lint diagnostics for {path}: expected {expected}, got {actual}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--validate-manifest", action="store_true")
    parser.add_argument("--timeout", type=int, default=600)
    args = parser.parse_args()
    if args.timeout <= 0:
        parser.error("--timeout must be positive")
    manifest = load_cases()
    imports = list(import_cases())
    if args.validate_manifest:
        print(f"ERGO_MANIFEST_OK: {len(manifest['positive'])} equivalence, "
              f"{len(manifest['negative'])} negative, {len(imports)} import cases; compiler not run")
        return 0
    for required in ("scripts/ouro1.sh", "scripts/build_tool.sh", "compiler/stage0"):
        if not (ROOT / required).exists():
            raise RuntimeError("full checkout required; missing " + required)
    out = ROOT / "_build/language_ergonomics"
    out.mkdir(parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix="run-", dir=out))
    command_number = 0

    def run(command, *, fail_marker=None, expected_exit=0):
        nonlocal command_number
        command_number += 1
        result = subprocess.run(command, cwd=ROOT, capture_output=True, text=True,
                                encoding="utf-8", errors="replace", timeout=args.timeout,
                                env=os.environ.copy(), check=False)
        text = result.stdout + result.stderr
        (work / f"command-{command_number:03d}.log").write_text(
            repr(command) + "\nexit=" + str(result.returncode) + "\n" + text, encoding="utf-8")
        if fail_marker is None:
            if result.returncode != expected_exit:
                raise AssertionError(f"command failed ({result.returncode}): {command}\n{text}")
        elif result.returncode != 1 or fail_marker not in text:
            raise AssertionError(f"expected controlled rejection {fail_marker!r}: {command}\n{text}")
        return result

    def ouro(*arguments, fail_marker=None, expected_exit=0):
        return run(["sh", "scripts/ouro1.sh", *map(str, arguments)],
                   fail_marker=fail_marker, expected_exit=expected_exit)

    def lint(path, family, expected):
        result = ouro("lint", "--family", family, path, expected_exit=1 if expected else 0)
        assert_lint(result, path, expected)

    def checked(path):
        result = ouro("check", path, "60000")
        if "CHECK_OK" not in result.stdout + result.stderr:
            raise AssertionError("missing CHECK_OK: " + str(path))

    def binding_proof(path, valid):
        if valid:
            checked(path)
        else:
            ouro("check", path, "60000", fail_marker="CErr code=41 ")

    def fixture(name, source, dependencies):
        directory = work / name
        directory.mkdir(parents=True)
        for spelling, content in dependencies:
            target = directory / spelling
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content, encoding="utf-8")
        path = directory / "main.ouro"
        path.write_text(source, encoding="utf-8")
        return path

    # Build the parser laws with the current compiler to test current syntax.
    run([sys.executable, "scripts/ouro_build.py", "build"])
    match_binding_proofs(work / "multimatch-bindings", binding_proof)
    where_driver = work / "where-parser-laws"
    run(["sh", "scripts/build_tool.sh", "tests/language_ergonomics/where_parser_laws.ouro",
         str(where_driver), "60000"])
    if where_driver.with_suffix(".exe").exists():
        where_driver = where_driver.with_suffix(".exe")
    where_result = run([str(where_driver)])
    if where_result.stdout != "ERGO_WHERE_PARSER_OK\n" or where_result.stderr:
        raise AssertionError("native where parser laws did not report exact success")
    driver = work / "parser-laws"
    run(["sh", "scripts/build_tool.sh", "tests/language_ergonomics/parser_laws.ouro",
         str(driver), "60000"])
    if driver.with_suffix(".exe").exists():
        driver = driver.with_suffix(".exe")
    result = run([str(driver)])
    if "ERGO_PARSER_OK" not in result.stdout:
        raise AssertionError("native parser laws did not report success")

    for name, expected in (
        ("coalesce", "selected\nfallback\n"),
        ("match_bang", "action\ntrue branch\naction\nfalse branch\n"),
    ):
        runtime = work / (name + "-runtime")
        run(["sh", "scripts/build_tool.sh", f"tests/language_ergonomics/{name}_runtime.ouro",
             str(runtime), "60000"])
        if runtime.with_suffix(".exe").exists():
            runtime = runtime.with_suffix(".exe")
        result = run([str(runtime)])
        if result.stdout != expected or result.stderr:
            raise AssertionError(f"{name} runtime output: {result.stdout!r} / {result.stderr!r}")

    support = (("support.ouro", support_source()),)
    canary = fixture("canary", 'import "support.ouro";\ndef valid : ErgNat := ErgZero;\n', support)
    checked(canary)
    for case in manifest["positive"]:
        path = fixture(case["name"], render(case, work / case["name"]), support)
        checked(path)  # The kernel checks sugar == canonical via ErgRefl.
        original = path.read_text(encoding="utf-8")
        comments = [line[line.index("--"):] for line in original.splitlines() if "--" in line]
        ouro("fmt", "--write", path)
        first = path.read_bytes()
        checked(path)
        ouro("fmt", "--check", path)
        ouro("fmt", "--write", path)
        if first != path.read_bytes():
            raise AssertionError("formatter not idempotent: " + case["name"])
        formatted = first.decode("utf-8")
        if any(comment not in formatted for comment in comments):
            raise AssertionError("formatter lost a comment: " + case["name"])
        if "lint" in case:
            # Intentional shadowing/unused binders remain exact, required diagnostics.
            for variant, key in (("candidate", "sugar"), ("canonical", "canonical")):
                name = case["name"] + "-lint-" + variant
                lint_case = dict(case, source=f'def ergo_expansion_{variant} : ({case["type"]}) := {case[key]};')
                lint_path = fixture(name, render(lint_case, work / name), support)
                for family in ("language", "semantic"):
                    lint(lint_path, family, case["lint"][family][variant])
        else:
            for family in ("language", "semantic"):
                lint(path, family, [])
        ouro("fix", "--write", path)
        checked(path)
    for case in manifest["negative"]:
        path = fixture(case["name"], render(case, work / case["name"]), support)
        ouro("check", path, "60000", fail_marker="CHECK_FAIL")
    checked(canary)  # Toolchain failures must not turn negatives into a pass.
    for name, source, verdict, diagnostic, dependencies in imports:
        path = fixture("import-" + name, source, dependencies)
        if name in ("unicode", "unicode-single"):
            path = path.rename(path.with_name("корень 漢字.ouro"))
        if verdict == "fail":
            ouro("collect", path, fail_marker=diagnostic)
            continue
        checked(path)
        collected = ouro("collect", path).stdout.replace("\\", "/")
        for suffix in ("left/common.ouro", "right/common.ouro"):
            if sum(line.strip().endswith(suffix) for line in collected.splitlines()) != 1:
                raise AssertionError("dependency missing or duplicated: " + name + " / " + suffix)
        ouro("fmt", "--write", path)
        first = path.read_bytes()
        ouro("fmt", "--check", path)
        ouro("fmt", "--write", path)
        if first != path.read_bytes():
            raise AssertionError("import formatting not idempotent: " + name)
        checked(path)
        # A duplicate first path must not cause deletion of the whole group.
        ouro("fix", "--write", path)
        checked(path)
    checked(canary)
    print(f"ERGO_SUITE_OK: {command_number} commands; logs: {work}")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (OSError, ValueError, KeyError, RuntimeError, AssertionError, subprocess.TimeoutExpired) as error:
        print("ERGO_SUITE_FAIL: " + str(error), file=sys.stderr)
        raise SystemExit(1) from error
