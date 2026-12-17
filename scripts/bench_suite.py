#!/usr/bin/env python3
"""Seed wall-clock harness for packaged check/fmt/help.

This is a local timing seed, not a headline performance claim. Numeric
thresholds are recorded only after two local runs; this suite does not
enforce them. Exit 1 only when a non-skipped command fails (unexpected
return code). Missing ``sh`` writes a SKIP report and exits 0.

Opt-in quality benchmarks use prebuilt executables and an immutable corpus:
  python scripts/bench_suite.py --quality-manifest quality/linter_bench.json \
    --corpus /fixed/corpus --bin-dir /before/bin --label BASE --out _build/perf-before
Repeat with --bin-dir /after/bin --label HEAD --out _build/perf-after
and --before _build/perf-before/report.json. Prepare package dependencies before
fingerprinting the corpus. No builds, cache flushing or fixture mutation occur
inside a timed command. The output directory must not already exist.
Use --case language-small --case semantic-small to run only those cases.
Use the same case selection for both runs when comparing reports.
Use --pair-with /before/bin to interleave baseline and candidate samples in
one run. The paired report keeps each order and compares exact output bytes.

For the Windows x86-64 U32 sum benchmark, generate a corpus and build the
program separately with a prebuilt ouro-native-build driver:
  python scripts/bench_suite.py --sum-u32-corpus --out _build/sum-u32-corpus
  python scripts/bench_suite.py --sum-u32-build --source samples/bench/sum_u32.ouro \
    --producer /path/to/ouro-native-build --out _build/sum-u32-bin
  python scripts/bench_suite.py --sum-u32-manifest _build/sum-u32-corpus/manifest.json \
    --corpus _build/sum-u32-corpus --bin-dir _build/sum-u32-bin --label HEAD \
    --out _build/sum-u32-measurements
Each binary receives a corpus path with little-endian U32 words. The runner
requires the exact decimal checksum with LF, empty stderr, and exit 0 from
every process. Use --pair-with to add a separately recorded build. The
default is three warmups and twenty fresh-process samples per variant.

Run --core-conversion EXECUTABLE to measure the prebuilt Core conversion probe.
Use --rounds and --samples to set the fixture rounds and measured pairs.

Quality cases use one warmup and five fresh-process measurements by default.
The JSON report retains all samples, median wall and CPU time, and median and
maximum memory peaks. Unavailable counters are null. POSIX reports the largest
descendant RSS high-water mark. Windows reports peak Job commit. Wall and CPU
time include the bounded process launcher. Only unpaired quality runs normalize
UTF-8 errors and CRLF. Check rule coverage and fix results separately.
Timeout/OOM/spawn failures and changed ordered output are never valid speedups.
Run --quality-selftest for host protocol tests without running Ouro.
"""
from __future__ import annotations

import argparse
import json
import os
import platform
import re
import shlex
import shutil
import struct
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from queue import Empty, Queue
from threading import Thread
from typing import Any, Callable, Optional, Sequence

from repo_support import bind_relative_path, finite_number, sha256_bytes, sha256_file, write_json_atomic

ROOT = Path(__file__).resolve().parents[1]
rel = bind_relative_path(ROOT, resolve=True)
REPORT_KIND = "ouro.bench-suite.v1"
THRESHOLD_POLICY = (
    "Numeric wall-clock thresholds are not enforced yet; this seed records "
    "host timings only until two local runs exist."
)


@dataclass(frozen=True)
class Case:
    name: str
    argv: tuple[str, ...]
    expected_returncode: int


CASES: tuple[Case, ...] = (
    Case("check-io", ("scripts/ouro1.sh", "check", "std/io.ouro"), 0),
    Case("fmt-check-io", ("scripts/ouro1.sh", "fmt", "--check", "std/io.ouro"), 0),
    # ouro1 help prints usage and exits 2; that is the success path.
    Case("help", ("scripts/ouro1.sh", "help"), 2),
)


def resolve_sh() -> str | None:
    found = shutil.which("sh")
    if found:
        return found
    roots = [os.environ.get("ProgramFiles", r"C:\Program Files")]
    pf86 = os.environ.get("ProgramFiles(x86)")
    if pf86:
        roots.append(pf86)
    for root in roots:
        for rel_sh in (Path("Git") / "bin" / "sh.exe", Path("Git") / "usr" / "bin" / "sh.exe"):
            candidate = Path(root) / rel_sh
            if candidate.is_file():
                return str(candidate)
    return None


def host_meta() -> dict[str, str]:
    return {
        "system": platform.system(),
        "machine": platform.machine(),
        "python_version": platform.python_version(),
    }


def write_markdown(path: Path, report: dict[str, Any]) -> None:
    lines = [
        "# Ouro bench suite",
        "",
        f"Status: `{report['status']}`",
        (
            "Host: `{system}` `{machine}` Python `{python_version}`".format(
                **report["host"]
            )
        ),
        "",
        "| Name | Elapsed ms | Return | Skipped | Command |",
        "| --- | ---: | ---: | --- | --- |",
    ]
    for row in report["commands"]:
        rc = row["returncode"]
        rc_text = "" if rc is None else str(rc)
        skipped = "yes" if row["skipped"] else "no"
        lines.append(
            "| {name} | {elapsed} | {rc} | {skipped} | `{cmd}` |".format(
                name=row["name"],
                elapsed=row["elapsed_ms"],
                rc=rc_text,
                skipped=skipped,
                cmd=shlex.join(row["argv"]),
            )
        )
    lines.extend(
        [
            "",
            THRESHOLD_POLICY,
            "",
            "Generated by `python3 scripts/bench_suite.py`.",
            "",
        ]
    )
    path.write_text("\n".join(lines), encoding="utf-8")


def skipped_row(case: Case) -> dict[str, Any]:
    return {
        "name": case.name,
        "argv": ["sh", *case.argv],
        "elapsed_ms": 0,
        "returncode": None,
        "skipped": True,
    }


def run_case(case: Case, env: dict[str, str], sh: str) -> dict[str, Any]:
    argv = [sh, *case.argv]
    print(f"BENCH_START {case.name} cmd={shlex.join(argv)}")
    started = time.perf_counter()
    proc = subprocess.run(
        argv,
        cwd=ROOT,
        env=env,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
    )
    elapsed_ms = round((time.perf_counter() - started) * 1000.0, 3)
    ok = proc.returncode == case.expected_returncode
    print(
        f"BENCH_DONE {case.name} rc={proc.returncode} expected={case.expected_returncode} "
        f"elapsed_ms={elapsed_ms} ok={int(ok)}"
    )
    if not ok and proc.stdout:
        tail = proc.stdout.splitlines()[-40:]
        for line in tail:
            print(line)
    return {
        "name": case.name,
        "argv": argv,
        "elapsed_ms": elapsed_ms,
        "returncode": proc.returncode,
        "skipped": False,
        "expected_returncode": case.expected_returncode,
        "ok": ok,
    }


def write_report(out: Path, *, status: str, commands: list[dict[str, Any]], skip_reason: str | None, started: float) -> Path:
    report = {
        "kind": REPORT_KIND,
        "status": status,
        "pass": status != "FAIL",
        "out": rel(out),
        "host": host_meta(),
        "policy": {"thresholds": THRESHOLD_POLICY},
        "skip_reason": skip_reason,
        "commands": commands,
        "elapsed_ms": round((time.perf_counter() - started) * 1000.0, 3),
    }
    json_path = out / "report.json"
    md_path = out / "report.md"
    write_json_atomic(json_path, report)
    write_markdown(md_path, report)
    print(f"BENCH_SUITE: {status} report={rel(json_path)}")
    return json_path


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--out", default="_build/bench", help="report directory (default: _build/bench)")
    args = ap.parse_args(argv)

    out = Path(args.out)
    if not out.is_absolute():
        out = ROOT / out
    out.mkdir(parents=True, exist_ok=True)
    started = time.perf_counter()

    sh = resolve_sh()
    if sh is None:
        commands = [skipped_row(case) for case in CASES]
        write_report(out, status="SKIP", commands=commands, skip_reason="sh not found", started=started)
        return 0

    env = os.environ.copy()
    env.setdefault("OURO_ROOT", str(ROOT))
    env.setdefault("PYTHON", sys.executable)
    sh_dir = str(Path(sh).resolve().parent)
    env["PATH"] = sh_dir + os.pathsep + env.get("PATH", "")

    commands = [run_case(case, env, sh) for case in CASES]
    failed = [row for row in commands if not row.get("skipped") and not row.get("ok")]
    status = "FAIL" if failed else "PASS"
    write_report(out, status=status, commands=commands, skip_reason=None, started=started)
    return 1 if failed else 0


# Quality benchmarks use a separate report schema. Compare prebuilt revisions
# with the same corpus, manifest, and budgets.
QUALITY_KIND = "ouro.quality-bench.v1"
QUALITY_CORPUS_IGNORED = frozenset({".git", "_build", "_cache"})
SUM_U32_KIND = "ouro.sum-u32-bench.v1"
SUM_U32_BUILD_KIND = "ouro.sum-u32-build.v1"
SUM_U32_IMAGE = "sum-u32.exe"
SUM_U32_TARGET = "x86_64-windows"
U32_MODULUS = 2**32
SUM_U32_CASES = (
    (0, ()),
    (1, (0,)),
    (2, (U32_MODULUS - 1, 1)),
    (3, (0x01020304, 0xFF8000FF, 17)),
    (4, (U32_MODULUS - 1, 0, U32_MODULUS - 1, 0)),
    (5, None),
    (1024, None),
    (65536, None),
    (1048576, None),
)


def sum_u32_cases(seed):
    word = struct.Struct("<I")
    for count, values in SUM_U32_CASES:
        input_bytes = bytearray(word.size * count)
        if values is None:
            value = seed
            for index in range(count):
                value = (1664525 * value + 1013904223) % U32_MODULUS
                word.pack_into(input_bytes, index * word.size, value)
        else:
            for index, value in enumerate(values):
                word.pack_into(input_bytes, index * word.size, value)
        checksum = sum(value for (value,) in word.iter_unpack(input_bytes)) % U32_MODULUS
        yield {"name": f"n{count}", "elements": count, "input_bytes": len(input_bytes),
               "input_sha256": sha256_bytes(input_bytes), "checksum": checksum,
               "stdout_sha256": sha256_bytes(f"{checksum}\n".encode("ascii"))}, input_bytes


def sum_u32_corpus_main(argv):
    parser = argparse.ArgumentParser(description="Generate the versioned little-endian U32 sum corpus")
    parser.add_argument("--sum-u32-corpus", action="store_true")
    parser.add_argument("--seed", type=int, default=0)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        args.out.mkdir(parents=True, exist_ok=False)
        seed = args.seed % U32_MODULUS
        cases = []
        for case, input_bytes in sum_u32_cases(seed):
            (args.out / f"{case['name']}.u32").write_bytes(input_bytes)
            cases.append(case)
        manifest = args.out / "manifest.json"
        write_json_atomic(manifest, {"kind": SUM_U32_KIND, "seed": seed, "cases": cases})
    except OSError as error:
        print(f"SUM_U32_CORPUS: FAIL {error}", file=sys.stderr)
        return 1
    print(f"SUM_U32_CORPUS: PASS manifest={manifest}")
    return 0


def sum_u32_manifest(data, corpus):
    if (not isinstance(data, dict) or set(data) != {"kind", "seed", "cases"}
            or data["kind"] != SUM_U32_KIND or type(data["seed"]) is not int
            or not 0 <= data["seed"] < U32_MODULUS or not isinstance(data["cases"], list)
            or len(data["cases"]) != len(SUM_U32_CASES)):
        raise ValueError("invalid U32 sum corpus manifest")
    inputs = []
    cases = []
    for declared, (case, _) in zip(data["cases"], sum_u32_cases(data["seed"]), strict=True):
        name = case["name"]
        if quality_digest(declared) != quality_digest(case):
            raise ValueError(f"{name}: U32 sum corpus manifest differs from the generator")
        filename = f"{name}.u32"
        path = corpus / filename
        if path.is_symlink() or not path.is_file() or path.stat().st_size != case["input_bytes"]:
            raise ValueError(f"{path}: U32 sum input is missing or has the wrong length")
        inputs.append(filename)
        cases.append({"name": name, "argv": [f"{{bin}}/{SUM_U32_IMAGE}", filename],
                      "expected_returncode": 0, "oracle": case})
    return {"kind": data["kind"], "inputs": inputs, "cases": cases}


def sum_u32_build_inputs(source, source_root):
    from frontend_regen import capture_unit_inputs

    def read_source(path):
        resolved = path.resolve(strict=True)
        if not resolved.is_relative_to(source_root):
            raise ValueError(f"source escapes the build root: {path}")
        return resolved.read_bytes()

    try:
        closures, sources = capture_unit_inputs([source], source_root=source_root, read_source=read_source)
    except SystemExit as error:
        raise ValueError(str(error)) from error
    return closures[source], {name: item.sha256 for name, item in sources.items()}


def sum_u32_producer(producer):
    identity = {"sha256": sha256_file(producer), "receipt": None, "receipt_sha256": None}
    for name in dict.fromkeys((producer.name + ".build.json", producer.stem + ".build.json")):
        receipt_path = producer.with_name(name)
        if receipt_path.is_file():
            receipt_bytes = receipt_path.read_bytes()
            receipt = json.loads(receipt_bytes)
            if (receipt["kind"] != "ouro.native-tool-build.v1"
                    or receipt["binary_sha256"] != identity["sha256"]
                    or receipt["key"] != quality_digest(receipt["inputs"])):
                raise ValueError(f"producer build receipt differs: {receipt_path}")
            identity.update(receipt=str(receipt_path), receipt_sha256=sha256_bytes(receipt_bytes))
            break
    return identity


def check_sum_u32_image(image):
    with image.open("rb") as stream:
        image_size = os.fstat(stream.fileno()).st_size
        dos = stream.read(64)
        if len(dos) != 64 or dos[:2] != b"MZ":
            raise ValueError(f"{image}: missing PE DOS header")
        offset, = struct.unpack_from("<I", dos, 0x3C)
        if not 64 <= offset <= image_size - 26:
            raise ValueError(f"{image}: invalid PE header offset")
        stream.seek(offset)
        header = stream.read(26)
    if len(header) != 26:
        raise ValueError(f"{image}: truncated PE header")
    machine, = struct.unpack_from("<H", header, 4)
    optional_size, magic = struct.unpack_from("<H2xH", header, 20)
    if header[:4] != b"PE\0\0" or machine != 0x8664 or magic != 0x20B:
        raise ValueError(f"{image}: expected Windows x86-64 PE32+")
    if not 2 <= optional_size <= image_size - offset - 24:
        raise ValueError(f"{image}: invalid PE optional header size")


def sum_u32_build_main(argv):
    from ourosmith.limits import clean_env, run_limited_bytes

    parser = argparse.ArgumentParser(description="Build a U32 sum PE with a prebuilt ouro-native-build driver")
    parser.add_argument("--sum-u32-build", action="store_true")
    parser.add_argument("--producer", type=Path, required=True)
    parser.add_argument("--source", type=Path, required=True, help="entry path relative to the source root")
    parser.add_argument("--source-root", type=Path, default=ROOT)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--timeout", type=float, default=600)
    parser.add_argument("--memory-mib", type=int, default=3072)
    args = parser.parse_args(argv)
    try:
        producer = args.producer.resolve(strict=True)
        source_root = args.source_root.resolve(strict=True)
        source = (source_root / args.source).resolve(strict=True).relative_to(source_root).as_posix()
        units, sources = sum_u32_build_inputs(source, source_root)
        identity = sum_u32_producer(producer)
        revision = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=source_root,
                                           timeout=10, text=True).strip()
        out = args.out.resolve()
        out.mkdir(parents=True, exist_ok=False)
        image = out / SUM_U32_IMAGE
        command = [str(producer), source, image.as_posix(), *units]
        env = clean_env()
        env["OURO_ROOT"] = str(source_root)
        result = run_limited_bytes(command, cwd=source_root, env=env,
                                   timeout_s=args.timeout, memory_mb=args.memory_mib)
        (out / "build.stdout").write_bytes(result.stdout)
        (out / "build.stderr").write_bytes(result.stderr)
        expected_stdout = (image.as_posix() + "\n").encode("utf-8")
        if (result.status != "ok" or result.returncode != 0 or result.stderr
                or result.stdout.replace(b"\r\n", b"\n") != expected_stdout
                or image.is_symlink() or not image.is_file()):
            raise ValueError(f"producer failed ({result.status}, exit {result.returncode}); see build logs in {out}")
        check_sum_u32_image(image)
        if sum_u32_build_inputs(source, source_root) != (units, sources) or sum_u32_producer(producer) != identity:
            raise ValueError("producer or source inputs changed during build")
        receipt = out / f"{SUM_U32_IMAGE}.build.json"
        write_json_atomic(receipt, {"kind": SUM_U32_BUILD_KIND, "target": SUM_U32_TARGET, "revision": revision,
            "source": source, "sources": sources, "argv": command, "cwd": str(source_root), "host": host_meta(),
            "producer": identity, "elapsed_s": result.elapsed_s, "binary_sha256": sha256_file(image),
            "image_bytes": image.stat().st_size, "stdout_sha256": sha256_bytes(result.stdout),
            "stderr_sha256": sha256_bytes(result.stderr), "timeout_s": args.timeout, "memory_mib": args.memory_mib})
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as error:
        print(f"SUM_U32_BUILD: FAIL {error}", file=sys.stderr)
        return 1
    print(f"SUM_U32_BUILD: PASS receipt={receipt}")
    return 0


def sum_u32_artifact(folder):
    image = folder / SUM_U32_IMAGE
    receipt = folder / f"{SUM_U32_IMAGE}.build.json"
    stdout = folder / "build.stdout"
    stderr = folder / "build.stderr"
    if any(path.is_symlink() or not path.is_file() for path in (image, receipt, stdout, stderr)):
        raise ValueError(f"{folder}: missing U32 sum executable or build evidence")
    receipt_bytes = receipt.read_bytes()
    build = json.loads(receipt_bytes)
    if not isinstance(build, dict) or build.get("kind") != SUM_U32_BUILD_KIND or build.get("target") != SUM_U32_TARGET:
        raise ValueError(f"{receipt}: wrong U32 sum build receipt kind or target")
    command, sources = build.get("argv"), build.get("sources")
    if (not isinstance(command, list) or len(command) < 4
            or not all(isinstance(arg, str) and arg for arg in command)
            or not isinstance(sources, dict) or not finite_number(build.get("elapsed_s"))
            or build.get("source") != command[1] or command[1] not in sources
            or Path(command[2]).name != SUM_U32_IMAGE or len(command) != len(sources) + 3
            or set(command[3:]) != set(sources) or type(build.get("image_bytes")) is not int):
        raise ValueError(f"{receipt}: malformed U32 sum build receipt")
    check_sum_u32_image(image)
    if (build.get("binary_sha256") != sha256_file(image) or build["image_bytes"] != image.stat().st_size
            or build.get("stdout_sha256") != sha256_file(stdout)
            or build.get("stderr_sha256") != sha256_file(stderr) or stderr.stat().st_size):
        raise ValueError(f"{folder}: executable or build logs differ from the U32 sum build receipt")
    return {"image": str(image), "receipt_sha256": sha256_bytes(receipt_bytes), "build": build}


def quality_manifest(data: Any) -> dict[str, Any]:
    if not isinstance(data, dict) or set(data) != {"kind", "inputs", "cases"}:
        raise ValueError("manifest requires exactly kind, inputs and cases")
    if data["kind"] != QUALITY_KIND or not isinstance(data["inputs"], list) or not data["inputs"]:
        raise ValueError("wrong manifest kind or empty inputs")
    for path in data["inputs"]:
        if not isinstance(path, str) or not path or Path(path).is_absolute() or ".." in Path(path).parts:
            raise ValueError("inputs must be nonempty corpus-relative paths")
    if not isinstance(data["cases"], list) or not data["cases"]:
        raise ValueError("manifest has no cases")
    names: set[str] = set()
    for case in data["cases"]:
        if not isinstance(case, dict) or set(case) != {"name", "argv", "expected_returncode"}:
            raise ValueError("each case requires exactly name, argv, expected_returncode")
        name = case["name"]
        if not isinstance(name, str) or not name or any(c not in "abcdefghijklmnopqrstuvwxyz0123456789-_" for c in name) or name in names:
            raise ValueError("case names must be unique lowercase slugs")
        names.add(name)
        if not isinstance(case["argv"], list) or not case["argv"] or not all(isinstance(a, str) and a and "\0" not in a for a in case["argv"]):
            raise ValueError("argv must be a nonempty array of literal arguments")
        if type(case["expected_returncode"]) is not int or case["expected_returncode"] != 0:
            raise ValueError("timed quality commands must complete successfully (0); failed runs are not speedups")
    return data


def quality_digest(data: Any) -> str:
    return sha256_bytes(json.dumps(data, sort_keys=True, separators=(",", ":")).encode())


def quality_inputs(corpus: Path, inputs: list[str], *, ignored: frozenset[str] = QUALITY_CORPUS_IGNORED) -> str:
    """Fingerprint explicit fixed inputs, not an authority to reuse facts."""
    files: set[Path] = set()
    pending = [corpus / path for path in inputs]
    while pending:
        path = pending.pop()
        if path.is_symlink():
            raise ValueError(f"benchmark input is a symlink: {path}")
        path.resolve(strict=True).relative_to(corpus)
        if path.is_dir():
            pending.extend(p for p in path.iterdir() if p.name not in ignored)
        elif path.is_file():
            files.add(path)
        else:
            raise ValueError(f"not a regular input: {path}")
    if not files:
        raise ValueError("empty benchmark input inventory")
    return quality_digest([[path.relative_to(corpus).as_posix(), sha256_file(path)] for path in sorted(files)])


def quality_sample(request: dict[str, Any], out: Path) -> None:
    """One fresh supervisor per sample avoids cumulative ru_maxrss history."""
    from dataclasses import asdict
    from ourosmith.limits import clean_env, run_limited, run_limited_bytes

    env = clean_env()
    env["OURO_ROOT"] = request["corpus"]
    run = run_limited_bytes if request.get("capture_bytes") else run_limited
    result = run(request["argv"], cwd=Path(request["corpus"]), env=env,
                 timeout_s=request["timeout"], memory_mb=request["memory_mib"])
    row = asdict(result)
    row["peak_commit_mib"] = row.pop("peak_rss_mb") if os.name == "nt" else None
    row.pop("peak_rss_mb", None)
    row.update(cpu_s=None, peak_rss_mib=None)
    if os.name == "posix":
        import resource

        usage = resource.getrusage(resource.RUSAGE_CHILDREN)
        row["cpu_s"] = usage.ru_utime + usage.ru_stime
        # Maximum descendant high-water mark, not simultaneous tree RSS.
        scale = 1024 * 1024 if platform.system() == "Darwin" else 1024
        row["peak_rss_mib"] = usage.ru_maxrss / scale if usage.ru_maxrss > 0 else None
    for stream in ("stdout", "stderr"):
        captured = row.pop(stream)
        stream_path = out.with_suffix(f".{stream}")
        if isinstance(captured, bytes):
            stream_path.write_bytes(captured)
            stream_bytes = captured
        else:
            stream_path.write_text(captured, encoding="utf-8")
            stream_bytes = captured.encode("utf-8")
        row[f"{stream}_sha256"] = sha256_bytes(stream_bytes)
    if request.get("kind") != SUM_U32_KIND:
        row["counters"] = dict.fromkeys(("diagnostics", "parsed_files", "semantic_units",
            "duplicate_traversals", "cache_hits", "cache_misses", "definitions", "calls", "binders"))
    write_json_atomic(out, row)


def quality_signature(row: dict[str, Any]) -> tuple[Any, ...]:
    return row["returncode"], row["stdout_sha256"], row["stderr_sha256"]


def quality_summary(case: dict[str, Any], rows: list[dict[str, Any]], warmups: int) -> dict[str, Any]:
    import statistics

    if warmups < 1 or len(rows) - warmups < 3:
        raise ValueError("at least one warmup and three measured samples are required")
    expected = case["expected_returncode"]
    ok = all(row["status"] == "ok" and row["returncode"] == expected for row in rows)
    deterministic = all(quality_signature(row) == quality_signature(rows[0]) for row in rows)
    samples = rows[warmups:]
    result: dict[str, Any] = {"name": case["name"], "ok": ok and deterministic,
        "deterministic": deterministic, "signature": list(quality_signature(rows[0])), "samples": rows}
    for key in ("elapsed_s", "cpu_s", "peak_rss_mib", "peak_commit_mib"):
        values = [row[key] for row in samples]
        if any(value is not None and not finite_number(value) for value in values):
            raise ValueError(f"{case['name']}: invalid {key} measurement")
        result[key] = statistics.median(values) if all(value is not None for value in values) else None
        if key in ("peak_rss_mib", "peak_commit_mib"):
            result[f"max_{key}"] = max(values) if result[key] is not None else None
    if "oracle" in case:
        result["oracle"] = case["oracle"]
    else:
        result["diagnostics"] = None
    return result


def quality_compare(before: dict[str, Any], after: dict[str, Any]) -> list[dict[str, Any]]:
    import math

    for key in ("kind", "manifest_sha256", "inputs_sha256", "host", "settings"):
        if before.get(key) != after.get(key) or key not in before:
            raise ValueError(f"incomparable benchmark reports: {key}")
    if before["kind"] not in (QUALITY_KIND, SUM_U32_KIND) or before.get("pass") is not True or after.get("pass") is not True:
        raise ValueError("failed/incomplete reports are not performance evidence")
    if [r["name"] for r in before["cases"]] != [r["name"] for r in after["cases"]] or not before["cases"]:
        raise ValueError("benchmark case inventory changed")
    changes = []
    for old, new in zip(before["cases"], after["cases"], strict=True):
        if old["signature"] != new["signature"] or not old["ok"] or not new["ok"]:
            raise ValueError(f"diagnostic/status parity failed: {new['name']}")
        row: dict[str, Any] = {"name": new["name"]}
        if after["kind"] == QUALITY_KIND:
            row.update(diagnostics_before=None, diagnostics_after=None)
        for key in ("elapsed_s", "peak_rss_mib", "peak_commit_mib", "max_peak_rss_mib", "max_peak_commit_mib"):
            before_value = old.get(key) if key.startswith("max_") else old[key]
            after_value = new[key]
            for value in (before_value, after_value):
                if value is not None and (type(value) not in {int, float} or not math.isfinite(value) or value < 0):
                    raise ValueError("invalid measurement")
            delta_percent = ((after_value / before_value - 1) * 100
                             if before_value and after_value is not None else None)
            row[key] = {"before": before_value, "after": after_value, "delta_percent": delta_percent}
        changes.append(row)
    return changes


def quality_case_samples(case, corpus, binaries, out, settings, seed):
    paired = len(binaries) == 2
    capture_bytes = settings["output_metric"] == "raw-byte-streams"
    oracle = case.get("oracle")
    requests = {}
    samples: dict[str, list[dict[str, Any]]] = {variant: [] for variant in binaries}
    for variant, binary in binaries.items():
        command = [arg.format(bin=str(binary), corpus=str(corpus), exe=".exe" if os.name == "nt" else "") for arg in case["argv"]]
        if capture_bytes:
            executable = Path(command[0])
            if not executable.is_absolute() or not executable.is_file() or not executable.resolve().is_relative_to(binary):
                raise ValueError(f"executable must belong to the {variant} binary directory: {case['name']}")
        request = {"argv": command, "corpus": str(corpus), "timeout": settings["timeout"],
                   "memory_mib": settings["memory_mib"], "capture_bytes": capture_bytes}
        if oracle is not None:
            request["kind"] = SUM_U32_KIND
        request_file = (out / ("baseline-request.json" if variant == "baseline" else "request.json")).resolve()
        write_json_atomic(request_file, request)
        requests[variant] = request_file

    orders = []
    for index in range(settings["warmups"] + settings["repeats"]):
        order = list(binaries)
        if paired:
            digest = quality_digest([seed, case["name"], index])
            if int(digest[-1], 16) % 2:
                order.reverse()
            orders.append(order)
        for variant in order:
            sample_dir = out / "baseline" if variant == "baseline" else out
            output = (sample_dir / f"{case['name']}-{index}.json").resolve()
            # Every sample runs through the same bounded supervisor.
            subprocess.run([sys.executable, str(Path(__file__).resolve()), "--quality-sample",
                            str(requests[variant]), str(output)], check=True)
            row = json.loads(output.read_text(encoding="utf-8"))
            samples[variant].append(row)
            if oracle is not None and (row["status"] != "ok"
                    or quality_signature(row) != (case["expected_returncode"], oracle["stdout_sha256"], sha256_bytes(b""))):
                raise ValueError(f"{case['name']} {variant}: U32 sum oracle failed; see {output}")
    return ({variant: quality_summary(case, rows, settings["warmups"]) for variant, rows in samples.items()}, orders)


def quality_pair_ratios(baseline, candidate, warmups):
    import math

    ratios = []
    for base, head in zip(baseline["samples"][warmups:], candidate["samples"][warmups:], strict=True):
        first, second = base["elapsed_s"], head["elapsed_s"]
        if not all(type(value) in {int, float} and math.isfinite(value) and value > 0 for value in (first, second)):
            raise ValueError(f"invalid paired wall time: {candidate['name']}")
        ratio = first / second
        if not math.isfinite(ratio):
            raise ValueError(f"invalid paired ratio: {candidate['name']}")
        ratios.append(ratio)
    return ratios


def quality_main(argv: Sequence[str], *, sum_u32: bool = False) -> int:
    import math
    import statistics

    label = "SUM_U32_BENCH" if sum_u32 else "QUALITY_BENCH"
    parser = argparse.ArgumentParser(description="Benchmark prebuilt executables with a fixed corpus")
    parser.add_argument("--sum-u32-manifest" if sum_u32 else "--quality-manifest",
                        dest="manifest", type=Path, required=True)
    parser.add_argument("--corpus", type=Path, required=True)
    parser.add_argument("--bin-dir", type=Path, required=True)
    parser.add_argument("--label", required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--case", action="append", default=[], metavar="NAME", help="run this manifest case (repeatable, default: all cases)")
    comparison = parser.add_mutually_exclusive_group()
    comparison.add_argument("--before", type=Path)
    comparison.add_argument("--pair-with", type=Path, metavar="BASELINE_BIN_DIR")
    parser.add_argument("--pair-seed", type=int, default=20261129)
    parser.add_argument("--repeats", type=int, default=20 if sum_u32 else 5)
    parser.add_argument("--warmups", type=int, default=3 if sum_u32 else 1)
    parser.add_argument("--timeout", type=float, default=300)
    parser.add_argument("--memory-mib", type=int, default=3072)
    args = parser.parse_args(argv)
    try:
        if args.repeats < 3 or args.warmups < 1 or not math.isfinite(args.timeout) or args.timeout <= 0 or args.memory_mib <= 0:
            raise ValueError("need >=3 repeats, >=1 warmup and positive finite resource budgets")
        data = json.loads(args.manifest.read_text(encoding="utf-8"))
        corpus, binary = args.corpus.resolve(strict=True), args.bin_dir.resolve(strict=True)
        manifest = sum_u32_manifest(data, corpus) if sum_u32 else quality_manifest(data)
        selected = set(args.case)
        unknown = selected - {case["name"] for case in manifest["cases"]}
        if unknown:
            workload = "U32 sum" if sum_u32 else "quality"
            raise ValueError(f"unknown {workload} case(s): " + ", ".join(repr(name) for name in sorted(unknown)))
        binaries = {"candidate": binary}
        binary_digests = {}
        output_dir = args.out.resolve()
        if args.pair_with is not None:
            baseline = args.pair_with.resolve(strict=True)
            if baseline.is_relative_to(binary) or binary.is_relative_to(baseline):
                raise ValueError("paired binary directories must be disjoint")
            binaries = {"baseline": baseline, "candidate": binary}
            for variant, folder in binaries.items():
                if not folder.is_dir() or output_dir.is_relative_to(folder):
                    raise ValueError(f"paired output must be outside the {variant} binary directory")
                binary_digests[variant] = quality_inputs(folder, ["."], ignored=frozenset())
        artifacts = {}
        if sum_u32:
            if platform.system() != "Windows" or platform.machine().lower() not in {"amd64", "x86_64"}:
                raise ValueError("U32 sum timing requires a Windows x86-64 host")
            if any(output_dir.is_relative_to(folder) for folder in [corpus, *binaries.values()]):
                raise ValueError("U32 sum report must be outside the corpus and binary directories")
            artifacts = {name: sum_u32_artifact(folder) for name, folder in binaries.items()}
        before_inputs = quality_inputs(corpus, manifest["inputs"])
        if sum_u32:
            declared = sorted([filename, case["oracle"]["input_sha256"]]
                              for filename, case in zip(manifest["inputs"], manifest["cases"], strict=True))
            if before_inputs != quality_digest(declared):
                raise ValueError("U32 sum corpus bytes differ from the manifest")
        # Refuse reused output directories instead of reading stale samples.
        args.out.mkdir(parents=True, exist_ok=False)
        report: dict[str, Any] = {"kind": manifest["kind"], "label": args.label, "pass": False,
            "manifest_sha256": quality_digest(data), "inputs_sha256": before_inputs,
            "host": {**host_meta(), "node": platform.node(), "release": platform.release(), "cpus": os.cpu_count()},
            "settings": {"repeats": args.repeats, "warmups": args.warmups,
                "timeout": args.timeout, "memory_mib": args.memory_mib,
                "memory_metric": "job-commit" if os.name == "nt" else "max-descendant-rss",
                "output_metric": "raw-byte-streams" if binary_digests or sum_u32 else "ordered-utf8-replacement-lf-text"}, "cases": []}
        if sum_u32:
            report.update(target=SUM_U32_TARGET, corpus=str(corpus), corpus_seed=data["seed"], artifacts=artifacts,
                timing_scope="Whole process including input read and checksum output",
                unmeasured=["kernel time", "heap allocation counters", "live heap bytes", "compiler phase times", "IR structure"])
        if binary_digests:
            (args.out / "baseline").mkdir()
            report["paired"] = {"seed": args.pair_seed, "binary_inputs_sha256": binary_digests, "cases": []}
        write_json_atomic(args.out / "report.json", report)
        for case in manifest["cases"]:
            if selected and case["name"] not in selected:
                continue
            variants, orders = quality_case_samples(case, corpus, binaries, args.out, report["settings"], args.pair_seed)
            report["cases"].append(variants["candidate"])
            if binary_digests:
                report["paired"]["cases"].append({"name": case["name"], "order": orders, "baseline": variants["baseline"]})
            write_json_atomic(args.out / "report.json", report)
        if quality_inputs(corpus, manifest["inputs"]) != before_inputs:
            raise ValueError("benchmark inputs changed during measurement")
        if sum_u32 and {name: sum_u32_artifact(folder) for name, folder in binaries.items()} != artifacts:
            raise ValueError("U32 sum executable or build receipt changed during measurement")
        report["pass"] = all(case["ok"] for case in report["cases"])
        if args.before:
            report["comparison"] = quality_compare(json.loads(args.before.read_text(encoding="utf-8")), report)
        if binary_digests:
            if any(quality_inputs(path, ["."], ignored=frozenset()) != binary_digests[name]
                   for name, path in binaries.items()):
                raise ValueError("paired binary inputs changed during measurement")
            paired_rows = report["paired"]["cases"]
            baseline_cases = [row["baseline"] for row in paired_rows]
            before = dict(report, cases=baseline_cases, **{"pass": all(case["ok"] for case in baseline_cases)})
            report["comparison"] = quality_compare(before, report)
            for row, candidate in zip(paired_rows, report["cases"], strict=True):
                ratios = quality_pair_ratios(row["baseline"], candidate, args.warmups)
                row["wall_time_ratios"] = ratios
                row["median_wall_time_ratio"] = statistics.median(ratios)
        write_json_atomic(args.out / "report.json", report)
        print(f"{label}: {'PASS' if report['pass'] else 'FAIL'} report={args.out / 'report.json'}")
        return 0 if report["pass"] else 1
    except (OSError, ValueError, KeyError, TypeError, subprocess.CalledProcessError) as error:
        print(f"{label}: FAIL {error}", file=sys.stderr)
        return 1


def quality_selftest() -> int:
    """Host protocol assertions only; never native performance evidence."""
    import copy
    import unittest

    class QualityBenchTests(unittest.TestCase):
        def sample(self):
            return dict(status="ok", returncode=0, stdout_sha256="a", stderr_sha256="b",
                        elapsed_s=2.0, cpu_s=1.0, peak_rss_mib=30.0, peak_commit_mib=None)

        def report(self, rows=None):
            if rows is None:
                rows = [self.sample() for _ in range(4)]
            case = quality_summary(dict(name="small", expected_returncode=0), rows, 1)
            return dict(kind=QUALITY_KIND, manifest_sha256="m", inputs_sha256="i", host={}, settings={},
                        **{"pass": True}, cases=[case])

        def test_repeated_median_and_unavailable_metrics(self):
            rows = [self.sample() for _ in range(4)]
            rows[0]["elapsed_s"] = 999
            rows[2]["elapsed_s"] = 3
            result = quality_summary(dict(name="small", expected_returncode=0), rows, 1)
            self.assertTrue(result["ok"])
            self.assertEqual(result["elapsed_s"], 2)
            self.assertIsNone(result["peak_commit_mib"])
            self.assertIsNone(result["max_peak_commit_mib"])
            self.assertIsNone(result["diagnostics"])

        def test_maximum_peak_excludes_warmup_and_requires_all_samples(self):
            def measured(key, last):
                return self.report([{**self.sample(), key: peak} for peak in (999, 10, 20, last)])

            for key in ("peak_rss_mib", "peak_commit_mib"):
                before, after = measured(key, 30), measured(key, 45)
                self.assertEqual(before["cases"][0][key], 20)
                self.assertEqual(before["cases"][0][f"max_{key}"], 30)
                comparison = quality_compare(before, after)[0]
                self.assertEqual(comparison[key]["delta_percent"], 0)
                self.assertEqual(comparison[f"max_{key}"]["delta_percent"], 50)
                self.assertIsNone(measured(key, None)["cases"][0][f"max_{key}"])

        def test_previous_report_without_commit_maximum(self):
            before, after = self.report(), self.report()
            del before["cases"][0]["max_peak_commit_mib"]
            self.assertIsNone(quality_compare(before, after)[0]["max_peak_commit_mib"]["delta_percent"])

        def test_warmup_output_must_match(self):
            for key in ("stdout_sha256", "stderr_sha256"):
                rows = [self.sample() for _ in range(4)]
                rows[0][key] = "different"
                self.assertFalse(quality_summary(dict(name="small", expected_returncode=0), rows, 1)["ok"])

        def test_resources_fail_even_with_expected_exit(self):
            for status in ("memory", "timeout", "spawn-error"):
                rows = [dict(self.sample(), status=status) for _ in range(4)]
                self.assertFalse(quality_summary(dict(name="small", expected_returncode=0), rows, 1)["ok"])

        def test_single_run_rejected(self):
            with self.assertRaises(ValueError):
                quality_summary(dict(name="small", expected_returncode=0), [self.sample()], 0)

        def test_parity_and_input_changes_rejected(self):
            before = self.report()
            for key in ("kind", "manifest_sha256", "inputs_sha256", "host", "settings", "pass"):
                after = copy.deepcopy(before)
                after[key] = "changed"
                with self.assertRaises(ValueError):
                    quality_compare(before, after)
            for index in (0, 1, 2):
                after = copy.deepcopy(before)
                after["cases"][0]["signature"][index] = "changed"
                with self.assertRaises(ValueError):
                    quality_compare(before, after)

        def test_comparison_and_null(self):
            before, after = self.report(), self.report()
            after["cases"][0]["elapsed_s"] = 1
            result = quality_compare(before, after)[0]
            self.assertEqual(result["elapsed_s"]["delta_percent"], -50)
            self.assertIsNone(result["peak_commit_mib"]["delta_percent"])

        def test_invalid_numbers_rejected(self):
            before = self.report()
            for value in (float("nan"), float("inf"), -1, True):
                after = copy.deepcopy(before)
                after["cases"][0]["elapsed_s"] = value
                with self.assertRaises(ValueError):
                    quality_compare(before, after)
                rows = [self.sample() for _ in range(4)]
                rows[1]["peak_commit_mib"] = value
                with self.assertRaises(ValueError):
                    self.report(rows)

        def test_content_fingerprint_rejects_source_and_dependency_changes(self):
            import tempfile

            with tempfile.TemporaryDirectory() as directory:
                root = Path(directory).resolve()
                (root / "source.ouro").write_text("first")
                (root / "dep.ouro").write_text("first")
                initial = quality_inputs(root, ["source.ouro", "dep.ouro"])
                self.assertEqual(initial, quality_inputs(root, ["dep.ouro", "source.ouro"]))
                (root / "dep.ouro").write_text("other")
                self.assertNotEqual(initial, quality_inputs(root, ["source.ouro", "dep.ouro"]))
                (root / "dep.ouro").write_text("first")
                (root / "source.ouro").write_text("other")
                self.assertNotEqual(initial, quality_inputs(root, ["source.ouro", "dep.ouro"]))
                with self.assertRaises(FileNotFoundError):
                    quality_inputs(root, ["missing.ouro"])

        def test_sum_u32_known_words_and_seed(self):
            cases = list(sum_u32_cases(0))
            self.assertEqual([row["elements"] for row, _ in cases], [0, 1, 2, 3, 4, 5, 1024, 65536, 1048576])
            self.assertEqual([row["checksum"] for row, _ in cases[:6]], [0, 0, 0, 8520724, 4294967294, 1658342321])
            self.assertEqual(cases[2][1], b"\xff\xff\xff\xff\x01\x00\x00\x00")
            self.assertEqual(cases[5][1][:8], b"\x5f\xf3\x6e\x3c\x32\x29\x50\x47")
            self.assertEqual(cases[-1][0]["input_bytes"], 4194304)

        def test_sum_u32_raw_oracle_rejects_child_output(self):
            import tempfile

            exe = Path(sys.executable).resolve()
            settings = dict(timeout=10, memory_mib=256, warmups=1, repeats=3, output_metric="raw-byte-streams")
            with tempfile.TemporaryDirectory() as directory:
                corpus = Path(directory).resolve()
                args = [str(exe), "-c", "import sys; sys.stdout.buffer.write(b'0\\n')"]
                case = dict(name="n0", argv=args, expected_returncode=0,
                            oracle={"stdout_sha256": sha256_bytes(b"0\n")})
                out = corpus / "valid"
                out.mkdir()
                variants, _ = quality_case_samples(case, corpus, {"candidate": exe.parent}, out, settings, 0)
                self.assertTrue(variants["candidate"]["ok"])
                self.assertEqual((out / "n0-0.stdout").read_bytes(), b"0\n")
                for name, effect in (
                    ("wrong-checksum", "sys.stdout.buffer.write(b'1\\n')"),
                    ("crlf", "sys.stdout.buffer.write(b'0\\r\\n')"),
                    ("stderr", "sys.stdout.buffer.write(b'0\\n'); sys.stderr.write('wrong')"),
                    ("nonzero", "sys.stdout.buffer.write(b'0\\n'); sys.exit(7)"),
                ):
                    with self.subTest(name=name):
                        out = corpus / name
                        out.mkdir()
                        case["argv"] = [*args[:2], "import sys; " + effect]
                        with self.assertRaisesRegex(ValueError, "U32 sum oracle failed"):
                            quality_case_samples(case, corpus, {"candidate": exe.parent}, out, settings, 0)
                        self.assertTrue((out / "n0-0.json").is_file())
                        self.assertFalse((out / "n0-1.json").exists())

        def test_sum_u32_receipt_and_corpus_are_checked_before_timing(self):
            import tempfile
            from contextlib import redirect_stderr, redirect_stdout
            from io import StringIO
            from unittest.mock import patch

            from ourosmith import limits

            image_bytes = bytearray(256)
            image_bytes[:2] = b"MZ"
            struct.pack_into("<I", image_bytes, 0x3C, 64)
            struct.pack_into("<4sH", image_bytes, 64, b"PE\0\0", 0x8664)
            struct.pack_into("<H2xH", image_bytes, 84, 112, 0x20B)

            def produce(command, **_):
                Path(command[2]).write_bytes(image_bytes)
                return limits.RunBytesResult("ok", 0, (command[2] + "\n").encode(), b"", 1.5, 42, command)

            def run_sample(argv, **_):
                request, output = map(Path, argv[-2:])
                self.assertTrue(json.loads(request.read_bytes())["capture_bytes"])
                write_json_atomic(output, dict(self.sample(), stdout_sha256=sha256_bytes(b"0\n"),
                                               stderr_sha256=sha256_bytes(b"")))

            with (tempfile.TemporaryDirectory() as directory, redirect_stdout(StringIO()),
                  redirect_stderr(StringIO()) as stderr, patch.object(platform, "system", return_value="Windows"),
                  patch.object(platform, "machine", return_value="AMD64"),
                  patch(f"{__name__}.SUM_U32_CASES", SUM_U32_CASES[:3])):
                root = Path(directory).resolve()
                corpus, binaries = root / "corpus", root / "binaries"
                self.assertEqual(sum_u32_corpus_main(["--sum-u32-corpus", "--out", str(corpus)]), 0)
                manifest = corpus / "manifest.json"
                self.assertEqual(sum_u32_corpus_main(["--sum-u32-corpus", "--out", str(corpus)]), 1)
                exe = root / "producer.exe"
                exe.write_bytes(b"producer fixture")
                source_root = root / "snapshot"
                source_root.mkdir()
                source = "sum.ouro"
                (source_root / source).write_text('import "dep.ouro";\n', encoding="utf-8")
                (source_root / "dep.ouro").write_text("def value : Nat := 0;\n", encoding="utf-8")
                with (patch.object(limits, "run_limited_bytes", side_effect=produce),
                      patch.object(subprocess, "check_output", return_value="revision\n")):
                    self.assertEqual(sum_u32_build_main(["--sum-u32-build", "--source", source,
                        "--source-root", str(source_root), "--producer", str(exe), "--out", str(binaries)]), 0)
                evidence = sum_u32_artifact(binaries)["build"]
                self.assertEqual(evidence["producer"]["sha256"], sha256_file(exe))
                self.assertEqual(evidence["sources"], {name: sha256_file(source_root / name)
                                                     for name in (source, "dep.ouro")})
                self.assertEqual(evidence["argv"][3:], ["dep.ouro", source])
                self.assertEqual(evidence["cwd"], str(source_root))
                self.assertEqual(evidence["image_bytes"], len(image_bytes))
                cli = ["--sum-u32-manifest", str(manifest), "--corpus", str(corpus), "--bin-dir", str(binaries),
                       "--label", "fixture", "--case", "n2", "--repeats", "3", "--warmups", "1"]
                with patch.object(subprocess, "run", side_effect=run_sample) as launched:
                    out = root / "valid"
                    self.assertEqual(quality_main([*cli, "--out", str(out)], sum_u32=True), 0)
                    report = json.loads((out / "report.json").read_bytes())
                    self.assertEqual(report["cases"][0]["oracle"]["checksum"], 0)
                    self.assertEqual(report["artifacts"]["candidate"]["build"], evidence)
                    launched.reset_mock()
                    receipt = binaries / f"{SUM_U32_IMAGE}.build.json"
                    for name, change, diagnostic in (
                        ("wrong-target", {"target": "x86_64-linux"}, "wrong U32 sum build receipt kind or target"),
                        ("short-argv", {"argv": evidence["argv"][:2]}, "malformed U32 sum build receipt"),
                    ):
                        write_json_atomic(receipt, dict(evidence, **change))
                        self.assertEqual(quality_main([*cli, "--out", str(root / name)], sum_u32=True), 1)
                        self.assertIn(diagnostic, stderr.getvalue())
                    image = binaries / SUM_U32_IMAGE
                    for name, offset, value in (("wrong-machine", 68, 0x14C), ("wrong-magic", 88, 0x10B)):
                        changed = bytearray(image_bytes)
                        struct.pack_into("<H", changed, offset, value)
                        image.write_bytes(changed)
                        write_json_atomic(receipt, dict(evidence, binary_sha256=sha256_file(image)))
                        self.assertEqual(quality_main([*cli, "--out", str(root / name)], sum_u32=True), 1)
                        self.assertIn("expected Windows x86-64 PE32+", stderr.getvalue())
                    image.write_bytes(image_bytes)
                    write_json_atomic(receipt, evidence)
                    (binaries / "build.stdout").write_bytes(b"stale log")
                    self.assertEqual(quality_main([*cli, "--out", str(root / "bad-receipt")], sum_u32=True), 1)
                    self.assertIn("build logs differ", stderr.getvalue())
                    (binaries / "build.stdout").write_bytes((evidence["argv"][2] + "\n").encode())
                    (corpus / "n2.u32").write_bytes(bytes(8))
                    self.assertEqual(quality_main([*cli, "--out", str(root / "bad-corpus")], sum_u32=True), 1)
                    self.assertIn("corpus bytes differ", stderr.getvalue())
                    launched.assert_not_called()

        def test_manifest_rejects_duplicate_crash_and_empty(self):
            case = dict(name="small", argv=["{bin}/ouro-lint{exe}", "std/io.ouro"], expected_returncode=0)
            valid = dict(kind=QUALITY_KIND, inputs=["std"], cases=[case])
            self.assertEqual(quality_manifest(valid), valid)
            for invalid in (dict(valid, cases=[]), dict(valid, cases=[case, case]),
                            dict(valid, cases=[dict(case, expected_returncode=137)]),
                            dict(valid, cases=[dict(case, expected_returncode=1)]),
                            dict(valid, inputs=["../escape"]), dict(valid, cases=[dict(case, argv="sh command")])):
                with self.assertRaises(ValueError):
                    quality_manifest(invalid)

        def test_lint_cases_use_the_same_files_across_families(self):
            manifest = quality_manifest(json.loads((ROOT / "quality/linter_bench.json").read_text(encoding="utf-8")))
            commands = {case["name"]: case["argv"] for case in manifest["cases"]}
            prefix = ["{bin}/ouro-lint{exe}", "--deny", "--profile", "project"]
            for name, files in (("small", ["std/args.ouro"]),
                                ("shared-imports", ["std/args.ouro", "std/config.ouro", "std/table.ouro"])):
                self.assertEqual(commands[f"lint-{name}"], [*prefix, *files])
                for family in ("language", "style", "semantic"):
                    self.assertEqual(commands[f"{family}-{name}"], [*prefix, "--family", family, *files])

        def test_case_selection_and_comparison(self):
            import json
            import tempfile
            from contextlib import redirect_stderr, redirect_stdout
            from io import StringIO
            from unittest.mock import patch

            names = ("language-small", "semantic-small", "analyze-small")
            manifest = dict(kind=QUALITY_KIND, inputs=["."], cases=[
                dict(name=name, argv=["{bin}/ouro-lint{exe}", name], expected_returncode=0)
                for name in names
            ])
            launched = []

            def record_sample(argv, **_):
                request, output = map(Path, argv[-2:])
                launched.append(json.loads(request.read_text(encoding="utf-8"))["argv"][-1])
                write_json_atomic(output, self.sample())

            with (
                tempfile.TemporaryDirectory() as directory,
                patch.object(subprocess, "run", side_effect=record_sample),
                redirect_stdout(StringIO()),
                redirect_stderr(StringIO()) as stderr,
            ):
                root = Path(directory)
                corpus = root / "corpus"
                corpus.mkdir()
                (corpus / "source.ouro").write_text("fixture", encoding="utf-8")
                manifest_path = root / "manifest.json"
                write_json_atomic(manifest_path, manifest)
                cli = ["--quality-manifest", str(manifest_path), "--corpus", str(corpus),
                       "--bin-dir", str(root), "--repeats", "3"]

                def run(label, *args):
                    return quality_main([*cli, "--label", label, "--out", str(root / label), *args])

                self.assertEqual(run("all"), 0)
                self.assertEqual(launched, [name for name in names for _ in range(4)])
                launched.clear()
                selection = ("--case", names[2], "--case", names[0], "--case", names[2])
                self.assertEqual(run("subset", *selection), 0)
                self.assertEqual(launched, [names[0]] * 4 + [names[2]] * 4)
                subset_path = root / "subset" / "report.json"
                subset = json.loads(subset_path.read_text(encoding="utf-8"))
                self.assertEqual([case["name"] for case in subset["cases"]], [names[0], names[2]])
                self.assertEqual(subset["manifest_sha256"], quality_digest(manifest))
                self.assertEqual(run("matched", *selection, "--before", str(subset_path)), 0)
                self.assertEqual(run("mismatch", *selection, "--before", str(root / "all" / "report.json")), 1)
                self.assertIn("benchmark case inventory changed", stderr.getvalue())

                launched.clear()
                self.assertEqual(run("unknown", "--case", "unknown"), 1)
                self.assertIn("unknown quality case(s): 'unknown'", stderr.getvalue())
                self.assertFalse((root / "unknown").exists())
                manifest["cases"][1]["expected_returncode"] = 1
                write_json_atomic(manifest_path, manifest)
                self.assertEqual(run("invalid", *selection), 1)
                self.assertIn("timed quality commands must complete successfully", stderr.getvalue())
                self.assertFalse((root / "invalid").exists())
                self.assertEqual(launched, [])

        def test_paired_order_and_parity(self):
            import json
            import tempfile
            from contextlib import redirect_stderr, redirect_stdout
            from io import StringIO
            from unittest.mock import patch

            with tempfile.TemporaryDirectory() as directory:
                root = Path(directory).resolve()
                corpus = root / "corpus"
                baseline = root / "baseline"
                candidate = root / "candidate"
                for folder in (corpus, baseline, candidate):
                    folder.mkdir()
                (corpus / "source.ouro").write_text("fixture", encoding="utf-8")
                exe_name = "test.exe" if os.name == "nt" else "test"
                for folder in (baseline, candidate):
                    (folder / "receipt").write_bytes(b"unchanged")
                    (folder / "_cache").mkdir()
                    (folder / "_cache" / exe_name).write_bytes(folder.name.encode())
                manifest = root / "manifest.json"
                write_json_atomic(manifest, dict(kind=QUALITY_KIND, inputs=["."], cases=[
                    dict(name="one", argv=["{bin}/_cache/test{exe}"], expected_returncode=0)
                ]))
                calls: list[str] = []

                def record(argv, **_):
                    request_path, sample_path = map(Path, argv[-2:])
                    request = json.loads(request_path.read_text(encoding="utf-8"))
                    self.assertTrue(request["capture_bytes"])
                    variant = Path(request["argv"][0]).parent.parent.name
                    calls.append(variant)
                    if changed_binary:
                        (candidate / "_cache" / exe_name).write_bytes(b"mutated")
                    elapsed = 4 if variant == "baseline" else 2
                    signature = "different" if variant == "candidate" and changed_output else "a"
                    write_json_atomic(sample_path, dict(self.sample(), elapsed_s=elapsed, stdout_sha256=signature))

                cli = ["--quality-manifest", str(manifest), "--corpus", str(corpus),
                       "--bin-dir", str(candidate), "--label", "HEAD", "--repeats", "3",
                       "--pair-with", str(baseline)]
                changed_output = False
                changed_binary = False
                with (patch.object(subprocess, "run", side_effect=record),
                      redirect_stdout(StringIO()), redirect_stderr(StringIO()) as errors):
                    out = root / "valid"
                    self.assertEqual(quality_main([*cli, "--out", str(out)]), 0)
                    report = json.loads((out / "report.json").read_text(encoding="utf-8"))
                    row = report["paired"]["cases"][0]
                    self.assertEqual([variant for pair in row["order"] for variant in pair], calls)
                    self.assertEqual([set(pair) for pair in row["order"]], [{"baseline", "candidate"}] * 4)
                    self.assertEqual(row["wall_time_ratios"], [2, 2, 2])
                    changed_output = True
                    out = root / "invalid"
                    self.assertEqual(quality_main([*cli, "--out", str(out)]), 1)
                    report = json.loads((out / "report.json").read_text(encoding="utf-8"))
                    self.assertFalse(report["pass"])
                    self.assertNotIn("wall_time_ratios", report["paired"]["cases"][0])
                    changed_output = False
                    changed_binary = True
                    out = root / "mutated"
                    self.assertEqual(quality_main([*cli, "--out", str(out)]), 1)
                    self.assertIn("paired binary inputs changed", errors.getvalue())
                    report = json.loads((out / "report.json").read_text(encoding="utf-8"))
                    self.assertFalse(report["pass"])

    result = unittest.TextTestRunner(verbosity=2).run(unittest.defaultTestLoader.loadTestsFromTestCase(QualityBenchTests))
    return 0 if result.wasSuccessful() else 1


CONVERSION_SOURCE = ROOT / "samples/bench/core_suite.ouro"
CONVERSION_ENGINES = ("reference", "demand")
CONVERSION_TIMEOUT_S = 30
CONVERSION_LINE_LIMIT = 128
CONVERSION_VERIFIED = re.compile(rb"VERIFIED ([0-9]+) ([0-9]+) ([0-9]+)\r?\n")
CONVERSION_RESULT = re.compile(rb"RESULT ([0-9]+) ([0-9]+)\r?\n")


def conversion_positive_int(value: str) -> int:
    from conversion_trace import positive_int

    return positive_int(value)


def conversion_process(executable: Path, rounds: int, mode: str) -> tuple[bytes, int]:
    deadline = time.monotonic() + CONVERSION_TIMEOUT_S
    process = subprocess.Popen(
        [str(executable), "--rounds", str(rounds)], cwd=ROOT,
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
    )
    stdin, stdout, stderr = process.stdin, process.stdout, process.stderr
    assert stdin is not None and stdout is not None and stderr is not None
    events: Queue[tuple[bytes, int] | bytes | Exception] = Queue()
    command = mode.encode("ascii") + b"\n"

    def read_reply() -> tuple[bytes, int]:
        with stdin, stdout:
            ready = stdout.readline(CONVERSION_LINE_LIMIT)
            if ready not in (b"READY\n", b"READY\r\n"):
                raise ValueError(f"expected READY, received {ready!r}")
            started = time.perf_counter_ns() if mode != "verify" else None
            stdin.write(command)
            stdin.flush()
            reply = stdout.readline(CONVERSION_LINE_LIMIT)
            elapsed_ns = time.perf_counter_ns() - started if started is not None else 0
            if stdout.read(1):
                raise ValueError("unexpected stdout after the result line")
            return reply, elapsed_ns

    def read_stderr() -> bytes:
        with stderr:
            return stderr.readline(CONVERSION_LINE_LIMIT)

    def publish(read: Callable[[], tuple[bytes, int] | bytes]) -> None:
        try:
            events.put(read())
        except (OSError, ValueError) as error:
            events.put(error)

    try:
        for read in (read_reply, read_stderr):
            Thread(target=publish, args=(read,), daemon=True).start()
        reply = None
        failure = None
        for _ in range(2):
            event = events.get(timeout=max(0, deadline - time.monotonic()))
            if isinstance(event, bytes):
                if event:
                    detail = event.rstrip(b"\r\n")
                    raise ValueError(f"{mode} produced unexpected stderr {detail!r}")
            elif isinstance(event, Exception):
                failure = event
                if process.poll() is None:
                    process.kill()
            else:
                reply = event
        if failure is not None:
            raise ValueError(f"{mode} failed ({failure})") from failure
        status = process.wait(timeout=max(0, deadline - time.monotonic()))
        if status != 0:
            raise ValueError(f"{mode} exited with status {status}")
    except (Empty, subprocess.TimeoutExpired) as error:
        raise ValueError(f"{mode} exceeded the {CONVERSION_TIMEOUT_S} s process timeout") from error
    finally:
        if process.poll() is None:
            process.kill()
            process.wait(timeout=1)
    assert reply is not None
    return reply


def conversion_counts(mode: str, pattern: re.Pattern[bytes], reply: bytes) -> tuple[int, ...]:
    match = pattern.fullmatch(reply)
    if match is None:
        raise ValueError(f"{mode} returned a malformed reply {reply!r}")
    return tuple(int(field) for field in match.groups())


def conversion_measure(executable: Path, rounds: int, samples: int) -> None:
    import statistics

    input_hashes = {path: sha256_file(path) for path in (executable, CONVERSION_SOURCE)}
    reply, _ = conversion_process(executable, rounds, "verify")
    cases, equal, boundaries = conversion_counts("verify", CONVERSION_VERIFIED, reply)
    if equal == 0 or equal >= cases or boundaries == 0:
        raise ValueError(f"verify reported {cases} cases, {equal} equal pairs and {boundaries} boundary cases")
    expected = (cases * rounds, equal * rounds)

    def run_engine(mode: str) -> int:
        reply, elapsed_ns = conversion_process(executable, rounds, mode)
        actual = conversion_counts(mode, CONVERSION_RESULT, reply)
        if actual != expected:
            raise ValueError(f"{mode} reported totals {actual}, expected {expected}")
        return elapsed_ns

    timings: dict[str, list[int]] = {mode: [] for mode in CONVERSION_ENGINES}
    for mode in CONVERSION_ENGINES:
        run_engine(mode)
    for index in range(samples):
        order = CONVERSION_ENGINES if index % 2 == 0 else CONVERSION_ENGINES[::-1]
        for mode in order:
            timings[mode].append(run_engine(mode))

    for path, digest in input_hashes.items():
        if sha256_file(path) != digest:
            raise ValueError(f"input changed during the benchmark ({path})")

    print("Wall time covers sending the command after READY through receipt of the result line.")
    print(f"rounds={rounds} pairs={samples} cases={cases} equal={equal} boundary_cases={boundaries}")
    print(f"executable_sha256={input_hashes[executable]} source_sha256={input_hashes[CONVERSION_SOURCE]}")
    for mode in CONVERSION_ENGINES:
        times = timings[mode]
        print(f"{mode} samples_ns={times} median_ns={statistics.median(times)}")


def conversion_main(argv: Sequence[str]) -> int:
    parser = argparse.ArgumentParser(
        prog=f"{Path(__file__).name} --core-conversion",
        description="Measure fresh processes running the two Core conversion engines.",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    parser.add_argument("executable", type=Path, metavar="EXECUTABLE")
    parser.add_argument("--rounds", type=conversion_positive_int, default=20, help="fixture rounds per process")
    parser.add_argument("--samples", type=conversion_positive_int, default=5, help="measured engine pairs")
    args = parser.parse_args(argv)
    try:
        conversion_measure(args.executable.resolve(strict=True), args.rounds, args.samples)
    except (OSError, ValueError, subprocess.TimeoutExpired) as error:
        print(f"Conversion benchmark failed ({error}).", file=sys.stderr)
        return 1
    return 0


def dispatch(argv: Sequence[str]) -> int:
    if argv and argv[0] == "--core-conversion":
        return conversion_main(argv[1:])
    if argv and argv[0] == "--quality-sample":
        if len(argv) != 3:
            return 2
        quality_sample(json.loads(Path(argv[1]).read_text(encoding="utf-8")), Path(argv[2]))
        return 0
    if argv == ["--quality-selftest"]:
        return quality_selftest()
    if "--sum-u32-corpus" in argv:
        return sum_u32_corpus_main(argv)
    if "--sum-u32-build" in argv:
        return sum_u32_build_main(argv)
    if any(arg == "--sum-u32-manifest" or arg.startswith("--sum-u32-manifest=") for arg in argv):
        return quality_main(argv, sum_u32=True)
    if any(arg == "--quality-manifest" or arg.startswith("--quality-manifest=") for arg in argv):
        return quality_main(argv)
    return main(argv)


if __name__ == "__main__":
    raise SystemExit(dispatch(sys.argv[1:]))
