#!/usr/bin/env python3
import argparse
import re
import shlex
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[4]
sys.path.insert(0, str(ROOT / "scripts"))


def registry():
    from ci_sample_paths import CASE_MARKER, CASE_ROW, INVENTORY, _inventory
    from repo_support import read_json_object, sha256_file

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
        if golden and sha256_file(ROOT / golden) != baseline["run_golden_sha256"][path]:
            raise ValueError(f"{golden} SHA-256 mismatch")
    return expected, rows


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


def main():
    parser = argparse.ArgumentParser(description="Check the example registry, shell fixture and supplied Ouro log.")
    parser.add_argument("--suite-log", type=Path, help="full stdout from sh scripts/samples_suite.sh on this checkout")
    args = parser.parse_args()
    try:
        expected, rows = registry()
        print("PASS registry (6 checks, 2 stdout comparisons, 10 rejections)")
        check_stub()
        if not args.suite_log:
            print("NOT RUN Ouro (18 cases). Supply --suite-log from a complete sample suite run.")
            return 2
        check_log(args.suite_log, rows)
        for path in expected:
            print(f"PASS suite log {path}")
    except (OSError, subprocess.TimeoutExpired) as exc:
        print(f"BLOCKED {exc}", file=sys.stderr)
        return 2
    except ValueError as exc:
        print(f"FAIL {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
