#!/usr/bin/env python3
"""B7. Check alternating state transitions with the prepared C-host compiler."""
import argparse
from itertools import product
import os
from pathlib import Path
import platform
import re
import subprocess
import sys
from tempfile import TemporaryDirectory

sys.path.insert(0, str(Path(__file__).resolve().parents[5] / "scripts"))
from ourosmith.limits import clean_env, run_limited
from repo_support import configure_native_stack, hash_json, sha256_bytes, sha256_file, write_json_atomic

BIO = Path(__file__).resolve().parents[3]
ROOT = BIO.parents[1]
SIZES = (1, 8, 32, 128, 512)
MODES = ("plain", "indexed", "computed")
STATES = ("Cold", "Warm")
SEED = 7
# Count names and applications in each transition body and result type. Exclude the fixed prelude.
TERM_NODES = {"plain": 4, "indexed": 6, "computed": 8}


def program(mode, steps, broken):
    indexed = mode != "plain"

    def token(stage):
        return f"Token {stage}" if indexed else "Token"

    def value(stage):
        return f"MkToken {stage} {stage}" if indexed else f"MkToken {stage}"

    parameter = " (state : Stage)" if indexed else ""
    lines = [
        "inductive Stage : Type := | Cold : Stage | Warm : Stage;",
        "def flip (s : Stage) : Stage := match s with | Cold => Warm | Warm => Cold end;",
        f"inductive Token{parameter} : Type := | MkToken : Stage -> {token('state')};",
        f"def goWarm (_prior : {token('Cold')}) : {token('Warm')} := {value('Warm')};",
        f"def goCold (_prior : {token('Warm')}) : {token('Cold')} := {value('Cold')};",
        f"def step0 : {token('Cold')} := {value('Cold')};",
    ]
    for i in range(1, steps + 1):
        target = STATES[i % 2]
        previous = STATES[(i - 1) % 2]
        index = f"(flip {previous})" if mode == "computed" else target
        action = previous if broken and i == steps else target
        lines.append(f"def step{i} : {token(index)} := go{action} step{i - 1};")
    return ("\n".join(lines) + "\n").encode("ascii")


def verdict(result, path, steps):
    if result.ok and result.stdout == "CHECK_OK\n" and not result.stderr:
        return "CHECK_OK"
    if result.status != "ok":
        return result.status
    lines = result.stderr.splitlines()
    if (result.returncode == 1 and not result.stdout and "CHECK_OK" not in result.stderr
            and result.stderr.count("ouro1: CErr code=") == 1
            and lines[-3:-1] == ["CHECK_FAIL: front end rejected the input", "ouro1: CErr tag=0 n=1"]):
        if re.fullmatch(r"ouro1: CErr code=44 det=[0-9]+", lines[-1]):
            return "CheckResourceLimit"
        if (lines[0] == f"{path}: type mismatch in step{steps}"
                and re.fullmatch(r"ouro1: CErr code=41 det=[0-9]+", lines[-1])):
            return "CErr 41"
    return "unexpected output" if result.ok else result.classify()


def probe(args, entry, row):
    def run(phase, argv):
        result = run_limited(argv, cwd=ROOT, timeout_s=args.timeout, memory_mb=args.memory_mib,
                             env={**clean_env(), "OURO_ROOT": str(ROOT)})
        row[phase] = dict(argv=result.argv, status=result.status, exit=result.returncode,
                          elapsed_s=None if result.status == "spawn-error" else result.elapsed_s,
                          peak_job_commit_mib=result.peak_rss_mb if os.name == "nt" else None,
                          stdout=result.stdout, stderr=result.stderr)
        return result

    steps, mode, broken = row["steps"], row["mode"], row["broken_last"]
    source = program(mode, steps, broken)
    entry.write_bytes(source)
    path = entry.relative_to(ROOT).as_posix()
    row.update(source_bytes=len(source), source_sha256=sha256_bytes(source),
               transition_term_nodes=steps * TERM_NODES[mode],
               expected="CErr 41" if broken and mode != "plain" else "CHECK_OK")
    collected = run("collect", [str(args.collector), path])
    if not collected.ok or collected.stderr or collected.stdout.splitlines() != [path]:
        row.update(actual="collection failed", check=None)
        return
    if entry.read_bytes() != source:
        raise ValueError(f"{path} changed during collection")
    result = run("check", [str(args.compiler), "check", path, str(args.fuel), "--unit", path])
    row["actual"] = verdict(result, path, steps)
    if entry.read_bytes() != source:
        raise ValueError(f"{path} changed during checking")
    if row["actual"] == row["expected"]:
        row["status"] = "PASS"


def identities(args):
    modules = [BIO / "Ouro.seal", *BIO.glob("sci/*.ouro"), *BIO.glob("bio/*.ouro")]
    return dict(compiler_sha256=sha256_file(args.compiler), collector_sha256=sha256_file(args.collector),
                generator_sha256=sha256_file(Path(__file__)),
                package_sources_sha256=hash_json({p.relative_to(BIO).as_posix(): sha256_file(p) for p in modules}))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--compiler", type=Path, required=True)
    parser.add_argument("--collector", type=Path, required=True)
    parser.add_argument("--report", type=Path, required=True)
    parser.add_argument("--repeats", type=int, default=1)
    parser.add_argument("--fuel", type=int, default=16000)
    parser.add_argument("--timeout", type=int, default=8, help="seconds per process")
    parser.add_argument("--memory-mib", type=int, default=192)
    args = parser.parse_args()
    if min(args.repeats, args.fuel, args.timeout, args.memory_mib) < 1:
        parser.error("repeats, fuel, timeout and memory must be positive")
    rows = []
    report = dict(benchmark="B7", backend="C-host", status="FAIL", checks=rows, complete=False,
                  os=platform.platform(), cpu=platform.processor(), python=platform.python_version(),
                  seed=SEED, repeats=args.repeats, warmups=0, filesystem_cache="uncontrolled",
                  measurement="fresh process wall time including launcher", command=sys.argv,
                  fuel=args.fuel, timeout_s=args.timeout, memory_mib=args.memory_mib, imports=0)
    try:
        configure_native_stack()
        args.compiler = args.compiler.resolve(strict=True)
        args.collector = args.collector.resolve(strict=True)
        report["inputs"] = identities(args)
        out = ROOT / "_build/bio/06"
        out.mkdir(parents=True, exist_ok=True)
        cases = list(product(SIZES, MODES, (False, True)))
        report["planned_checks"] = len(cases) * args.repeats
        with TemporaryDirectory(dir=out) as work:
            for repeat in range(1, args.repeats + 1):
                order = sorted(cases, key=lambda case, n=repeat: hash_json([SEED, n, case]))
                for steps, mode, broken in order:
                    row = dict(repeat=repeat, steps=steps, mode=mode, broken_last=broken, status="FAIL")
                    rows.append(row)
                    probe(args, Path(work) / "chain.ouro", row)
        if identities(args) != report["inputs"]:
            raise ValueError("toolchain, generator or package sources changed")
        report["complete"] = len(rows) == report["planned_checks"] and all(
            row["actual"] in ("CHECK_OK", "CErr 41") for row in rows)
        if report["complete"] and all(row["status"] == "PASS" for row in rows):
            report["status"] = "PASS"
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
        report["error"] = str(error)
    report["first_resource_limit"] = {
        mode: min((row["steps"] for row in rows if row["mode"] == mode
                   and row.get("actual") == "CheckResourceLimit"), default=None)
        for mode in MODES
    }
    try:
        write_json_atomic(args.report, report)
    except OSError as error:
        print(f"FAIL B7 {error}", file=sys.stderr)
        return 1
    passed = sum(row["status"] == "PASS" for row in rows)
    print(f"{report['status']} B7 {passed}/{len(rows)} checks, report {args.report}")
    return int(report["status"] != "PASS")


if __name__ == "__main__":
    sys.exit(main())
