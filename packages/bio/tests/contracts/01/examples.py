#!/usr/bin/env python3
import argparse
import os
import re
import shlex
import shutil
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[4]
sys.path.insert(0, str(ROOT / "scripts"))


def registry():
    from ci_sample_paths import CASE_MARKER, CASE_ROW, INVENTORY, _inventory
    from repo_support import read_json_object, sha256_bytes

    baseline = read_json_object(HERE / "examples.json")
    groups = {"check": (list, 6), "run_golden_sha256": (dict, 2), "reject_type_mismatch": (list, 10)}
    if baseline.keys() != groups.keys():
        raise ValueError("examples.json has unexpected groups")
    for kind, (container, count) in groups.items():
        names = baseline[kind]
        if not isinstance(names, container) or len(names) != count or not all(isinstance(p, str) for p in names):
            raise ValueError(f"examples.json expects {count} paths in {kind}")
    expected = {path: kind for kind, names in baseline.items() for path in names}
    sources, _, _ = _inventory(ROOT)
    selected = {p for p in sources if p.startswith(("samples/scientific/", "samples/bioinformatics/"))}
    if len(expected) != 18 or selected != expected.keys():
        raise ValueError(f"{INVENTORY} differs from examples.json: {sorted(selected ^ expected.keys())}")

    listing = (ROOT / INVENTORY).read_text(encoding="utf-8").partition(CASE_MARKER)[2]
    rows = []
    goldens = {}
    for path, case in zip(sources, CASE_ROW.finditer(listing), strict=True):
        if path != case["source"]:
            raise ValueError(f"{INVENTORY} changed while reading {path}")
        _, _, _, accept, diagnostic, *_, suffix = shlex.split(case[0])
        rows.append(f"SAMPLES_OK {path}" + (f" {suffix}" if suffix else ""))
        if path not in expected:
            continue
        reject = expected[path] == "reject_type_mismatch"
        run = expected[path] == "run_golden_sha256"
        golden = Path(path).with_suffix(".golden").as_posix() if run else None
        if (accept != str(not reject) or diagnostic != ("type mismatch" if reject else "")
                or case["stdin"] or case["run"] != str(run) or case["golden"] != golden
                or suffix != ("rejected" if reject else "")):
            raise ValueError(f"{INVENTORY} changed expectations for {path}")
        if golden:
            goldens[path] = (ROOT / golden).read_bytes()
            if sha256_bytes(goldens[path]) != baseline["run_golden_sha256"][path]:
                raise ValueError(f"{golden} SHA-256 mismatch")
    return expected, rows, goldens


def check_stub():
    from ourosmith.host import shell

    tool = ROOT / "samples/bioinformatics/fixture_tool.sh"
    validated = b'{"validated":true,"schema":1,"read1":"missing-A","read2":"missing-B"}\n'
    for mode, args, code, stdout, stderr, files in (
        ("validate", ["missing-A", "missing-B"], 0, b"fixture validation complete\n", b"", {"out": validated}),
        ("fail", [], 23, b"", b"fixture alignment failed\n", {}),
        ("no-output", [], 0, b"fixture completed without output\n", b"", {}),
    ):
        with TemporaryDirectory() as work:
            result = subprocess.run([shell(), tool.as_posix(), mode, "out", *args], cwd=work,
                                    capture_output=True, timeout=10)
            actual = {p.name: p.read_bytes() for p in Path(work).iterdir()}
            if (result.returncode, result.stdout, result.stderr, actual) != (code, stdout, stderr, files):
                raise ValueError(f"fixture_tool.sh {mode} returned {result.returncode}, "
                                 f"stdout={result.stdout!r} stderr={result.stderr!r} files={actual!r}")
        print(f"PASS fixture_tool.sh {mode} exit={code} output={bool(files)}")


def check_log(log, rows):
    with log.open(encoding="utf-8") as stream:
        for expected in rows:
            actual = stream.readline().rstrip("\n")
            if actual != expected:
                raise ValueError(f"{log}: expected {expected!r}, got {actual!r}")
        summary = stream.readline().rstrip("\n")
        if not re.fullmatch(rf"SAMPLES_SUITE: PASS rows={len(rows)} out=.+", summary) or stream.readline():
            raise ValueError(f"{log}: expected one final PASS for {len(rows)} rows, got {summary!r}")


def run_programs(tools, goldens, work):
    from ourosmith.host import shell
    from ourosmith.limits import run_limited_bytes

    def execute(phase, command, cwd, env):
        result = run_limited_bytes(command, cwd=cwd, env=env, timeout_s=tools.timeout_s, memory_mb=tools.memory_mib)
        if result.status != "ok" or result.returncode != 0:
            detail = (result.stdout + result.stderr)[-2000:].decode("utf-8", errors="replace")
            raise ValueError(f"{phase} {result.status} exit={result.returncode}\n{detail}")
        return result.stdout

    build = [sys.executable, "-B", "scripts/native_tool_build.py", "--compiler", tools.compiler,
             "--jobs", "1", "--fuel", "60000"]
    binaries = {path: work / (Path(path).stem + ".exe") for path in goldens}
    for path, binary in binaries.items():
        build.extend(["--tool", path, binary])
    execute("build examples", build, ROOT, os.environ)

    # Both programs remove fixed relative output paths before invoking the fixture.
    fixture = Path("samples/bioinformatics/fixture_tool.sh")
    (work / fixture.parent).mkdir(parents=True)
    shutil.copyfile(ROOT / fixture, work / fixture)
    env = {**os.environ, "PATH": str(shell().parent) + os.pathsep + os.environ.get("PATH", "")}
    for path, binary in binaries.items():
        stdout = execute(f"run {path}", [binary], work, env)
        if stdout.replace(b"\r", b"") != goldens[path].replace(b"\r", b""):
            raise ValueError(f"{path} stdout differs from its golden")
        print(f"PASS run {path}", flush=True)


def run_local(args, expected, goldens):
    import fast_check as fast

    sys.path.insert(0, str(HERE.parent / "02"))
    from visibility import ProbeTools

    if args.compiler:
        os.environ["OURO1_COMPILER"] = str(args.compiler.resolve())
    if args.collector:
        os.environ["OURO_PREPARED_COLLECTOR"] = str(args.collector.resolve())
    # The sample suite uses 999999 for checks and build_tool.sh defaults to 60000 for builds.
    prepared = fast.prepared_toolchain(fast.build_directory(), 999999)
    tools = ProbeTools(prepared.compiler, prepared.collector, prepared.fuel, args.timeout, args.memory_mib)
    print(f"Ouro compiler={tools.compiler} collector={tools.collector}", flush=True)
    checked = []
    for path, kind in expected.items():
        units = tools.collect(path)
        before = fast.snapshot(units)
        reject = kind == "reject_type_mismatch"
        try:
            tools.check(units, timeout=args.timeout)
        except fast.ToolFailure as error:
            result = error.result
            output = result.stdout + result.stderr
            if (not reject or result.status != "ok" or result.returncode != 1
                    or "type mismatch" not in output or "CHECK_OK" in output):
                raise ValueError(f"check {path} failed: {error}") from error
        else:
            if reject:
                raise ValueError(f"check {path} unexpectedly succeeded")
        if fast.snapshot(units) != before:
            raise ValueError(f"{path} changed inputs during checking")
        if path in goldens:
            checked.append(before)
        else:
            print(f"PASS {kind} {path}", flush=True)
    out = ROOT / "_build/bio"
    out.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=out) as directory:
        run_programs(tools, goldens, Path(directory))
    if any(fast.snapshot(list(inputs)) != inputs for inputs in checked):
        raise ValueError("example inputs changed between checking and execution")
    print("PASS Ouro (18 cases)")


def main():
    parser = argparse.ArgumentParser(description="Check the example registry, shell fixture and Ouro examples.")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--suite-log", type=Path, help="full stdout from sh scripts/samples_suite.sh on this checkout")
    mode.add_argument("--run-local", action="store_true", help="check 18 examples, build and run both programs")
    parser.add_argument("--compiler", type=Path)
    parser.add_argument("--collector", type=Path)
    parser.add_argument("--timeout", type=int, default=300, help="seconds per local process")
    parser.add_argument("--memory-mib", type=int, default=2048, help="memory limit per local process")
    args = parser.parse_args()
    if args.timeout <= 0 or args.memory_mib <= 0:
        parser.error("--timeout and --memory-mib must be positive")
    try:
        expected, rows, goldens = registry()
        print("PASS registry (6 checks, 2 stdout comparisons, 10 rejections)")
        check_stub()
        if args.run_local:
            run_local(args, expected, goldens)
        elif args.suite_log:
            check_log(args.suite_log, rows)
            for path in expected:
                print(f"PASS suite log {path}")
        else:
            print("NOT RUN Ouro (18 cases). Use --run-local or supply --suite-log from a complete sample suite run.")
            return 2
    except (OSError, subprocess.TimeoutExpired) as exc:
        print(f"BLOCKED {exc}", file=sys.stderr)
        return 2
    except ValueError as exc:
        print(f"FAIL {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
