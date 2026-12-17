#!/usr/bin/env python3
"""CON-BIO-02. Check paired clients against the prepared Ouro toolchain."""
from __future__ import annotations

import argparse
from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from tempfile import TemporaryDirectory
from typing import TYPE_CHECKING

sys.path.insert(0, str(Path(__file__).resolve().parents[5] / "scripts"))
import fast_check as fast
from ourosmith.limits import run_limited

if TYPE_CHECKING:
    from collections.abc import Iterator

ROOT = fast.ROOT
BIO = ROOT / "packages/bio"
AXIS = BIO / "sci/axis.ouro"
ROUTES = ("direct", "alias", "open", "exposing", "intermediary")
AXIS_CASES = (*ROUTES, "size", "axiom", "mutation")
CASES = (*AXIS_CASES, *(f"bundle-{route}" for route in (*ROUTES, "axiom")))
PHASE = {0: "accepted", 95: "resolution", 41: "type", 47: "static"}


@dataclass(frozen=True)
class ProbeTools(fast.Toolchain):
    timeout_s: int
    memory_mib: int

    def execute(self, arguments: list[str], timeout: int) -> str:
        result = run_limited(arguments, cwd=ROOT, timeout_s=min(timeout, self.timeout_s),
                             memory_mb=self.memory_mib, env={**os.environ, "OURO_ROOT": str(ROOT)})
        if not result.ok:
            raise fast.ToolFailure(Path(arguments[0]).name, result)
        if result.stderr:
            raise ValueError(f"{arguments[0]} unexpected stderr: {result.stderr}")
        return result.stdout


def clients(work: Path, case: str) -> Iterator[tuple[str, int]]:
    def relative(path: Path) -> str:
        return Path(os.path.relpath(path, work)).as_posix()

    route = case.removeprefix("bundle-")
    bundle = route != case
    owner = relative(BIO / "bio/counts.ouro" if bundle else AXIS)
    if route == "axiom":
        typ = "AlignedBundle" if bundle else "Axis 2"
        # Both witnesses reduce to Z. Only the dependency check can reject the unused axiom.
        for value, code in (("Z", 0), ("fake", 47)):
            yield (f'import "{owner}";\naxiom fake : {typ};\n'
                   'def ordinaryWitness : Nat := let claim := fake in Z;\n'
                   f'static def staticWitness : Nat := let claim := {value} in Z;\n'), code
        return
    if case == "size":
        for size, code in ((2, 0), (3, 41)):
            yield f'import "{owner}";\ndef retag (axis : Axis 2) : Axis {size} := axis;\n', code
        return

    dependency = relative(AXIS if bundle else AXIS.with_name("fault.ouro"))
    if route == "intermediary":
        bridge = work / f"{case}-bridge.ouro"
        bridge.write_text(f'import "{owner}";\n', encoding="utf-8")
        owner = bridge.name
    if case == "mutation":
        source = AXIS.read_text(encoding="utf-8")
        private = "private inductive AxisStorage"
        if source.count(private) != 1:
            raise ValueError("expected one private AxisStorage declaration")
        (work / "fault.ouro").write_text(f'import "{dependency}";\n', encoding="utf-8")
        (work / "public.ouro").write_text(source.replace(private, "inductive AxisStorage"), encoding="utf-8")

    for code in (0, 95):
        forge = code == 95 or case == "mutation"
        target = "public.ouro" if case == "mutation" and code == 0 else owner
        header = f'import "{target}"'
        prefix = ""
        if route in ("alias", "open"):
            header += " as A"
            prefix = "A." if route == "alias" else "open A in "
        if route == "exposing":
            names = "MatchingPlan, AlignedBundle, alignCounts, aligned_rows" if bundle else "Axis, checkAxis, axisKeys"
            if forge:
                names += ", MkAligned" if bundle else ", AxisValue"
            header = f'import "{dependency}";\n{header} exposing ({names})'
        if bundle:
            body = (f"Right BioFault AlignedBundle ({prefix}MkAligned plan (aligned_rows other))" if forge
                    else f"{prefix}alignCounts StrictOrder plan")
            yield (f'{header};\n'
                   'def makeBundle (plan : MatchingPlan) (other : AlignedBundle)\n'
                   f'    : Either BioFault AlignedBundle := {body};\n'), code
            continue
        body = (f"Right BioFault (Axis 2) ({prefix}AxisValue 2 keys)" if forge
                else f"{prefix}checkAxis 2 keys")
        yield (f'{header};\n'
               f'def makeAxis (keys : List String) : Either BioFault (Axis 2) := {body};\n'
               'def observed : List String := match makeAxis ["a", "b"] with\n'
               '| Left _ => [] | Right axis => axisKeys 2 axis end;\n'), code


def check(tools: ProbeTools, work: Path, case: str, source: str, expected: int) -> dict:
    entry = work / f"{case}-{PHASE[expected]}.ouro"
    entry.write_text(source, encoding="utf-8")
    root = entry.relative_to(ROOT).as_posix()
    units = tools.collect(root)
    before = fast.snapshot(units)
    try:
        tools.check(units, timeout=tools.timeout_s)
    except fast.ToolFailure as failure:
        result = failure.result
        lines = result.stderr.splitlines()
        if (not expected or result.status != "ok" or result.returncode != 1 or result.stdout
                or "CHECK_OK" in result.stderr or result.stderr.count("ouro1: CErr code=") != 1
                or lines[-3:-1] != ["CHECK_FAIL: front end rejected the input", "ouro1: CErr tag=0 n=1"]
                or not re.fullmatch(rf"ouro1: CErr code={expected} det=[0-9]+", lines[-1])):
            raise
        constructor = "MkAligned" if case.startswith("bundle-") else "AxisValue"
        message = {95: rf"name is not accessible from this module in (?:A[@.])?{constructor}",
                   41: "type mismatch in retag", 47: "unsupported checker operation in staticWitness"}[expected]
        if not re.fullmatch(re.escape(root) + ": " + message, lines[0]):
            raise
        row = dict(exit=1, phase=PHASE[expected], diagnostic=lines[-1], message=lines[0])
    else:
        if expected:
            raise ValueError(f"{root} unexpectedly accepted, expected CErr {expected}")
        row = dict(exit=0, phase=PHASE[0], diagnostic="CHECK_OK")
    if fast.snapshot(units) != before:
        raise ValueError(f"{root} changed inputs during checking")
    return row


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    select = parser.add_mutually_exclusive_group()
    select.add_argument("--list", action="store_true")
    select.add_argument("--case", action="append", choices=CASES)
    select.add_argument("--light", action="store_true", help="check only Axis clients")
    parser.add_argument("--compiler", type=Path)
    parser.add_argument("--collector", type=Path)
    parser.add_argument("--timeout", type=int, default=8, help="seconds per process")
    parser.add_argument("--memory-mib", type=int, default=192, help="memory limit per process")
    args = parser.parse_args()
    if args.list:
        print(json.dumps(CASES))
        return 0
    if args.timeout <= 0 or args.memory_mib <= 0:
        parser.error("--timeout and --memory-mib must be positive")
    selected = list(dict.fromkeys(args.case or (AXIS_CASES if args.light else CASES)))
    report = {"contract": "CON-BIO-02", "selected": selected, "checks": [], "complete": False}
    try:
        if args.compiler:
            os.environ["OURO1_COMPILER"] = str(args.compiler.resolve())
        if args.collector:
            os.environ["OURO_PREPARED_COLLECTOR"] = str(args.collector.resolve())
        prepared = fast.prepared_toolchain(fast.build_directory(), 16000)
        tools = ProbeTools(prepared.compiler, prepared.collector, prepared.fuel, args.timeout, args.memory_mib)
        report.update(compiler=str(tools.compiler), collector=str(tools.collector), fuel=tools.fuel,
                      memory_mib=tools.memory_mib, timeout_s=tools.timeout_s)
        output = ROOT / "_build/bio/02"
        output.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(dir=output) as temp:
            work = Path(temp)
            for case in selected:
                for source, expected in clients(work, case):
                    row = {"case": case, "expected": expected}
                    report["checks"].append(row)
                    row.update(check(tools, work, case, source, expected))
        report.update(status="PASS", complete=set(selected) == set(CASES))
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
        report.update(status="FAIL", error=str(error))
    print(json.dumps(report))
    return int(report["status"] != "PASS")


if __name__ == "__main__":
    raise SystemExit(main())
