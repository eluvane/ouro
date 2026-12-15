"""Check enumeration previews and their native consumers in isolated source trees."""

import argparse
import hashlib
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

import frontend_regen
from api_baseline_regen import hash_text


ROOT = Path(__file__).resolve().parents[1]
HOST = "tools/analyze/host.ouro"
CONSUMER = "tests/enum_list/analyzer_consumer.ouro"
FAMILIES = "tests/enum_list/families.ouro"
FAMILY_CONSUMER = "tests/enum_list/consumer.ouro"
SELECT = [HOST, "AnalyzeRule", "analyzer_rule_values"]
PAIR = ["--declare", *SELECT, "analyzer_rule_count"]


def digest(data):
    return hashlib.sha256(data).hexdigest().encode()


def run(work, command, status=0):
    process = subprocess.run(command, cwd=work, capture_output=True, timeout=500)
    if process.returncode != status or process.stderr:
        raise ValueError(f"{command} expected {status}, got {process.returncode}: {process.stderr[:800]!r}")
    return process.stdout


def field(report, key):
    matches = [line[len(key) + 1:] for line in report.splitlines() if line.startswith(key + b"=")]
    if len(matches) != 1:
        raise ValueError(f"expected exactly one {key!r} in the preview")
    return matches[0]


def preview(work, tool, args, candidate, stale=False, *, root=HOST):
    before = (work / root).read_bytes()
    report = run(work, [tool, "--check", *args], int(stale))
    if (work / root).read_bytes() != before:
        raise ValueError("the preview modified its root")
    expected = {b"state": b"stale" if stale else b"unchanged", b"original.compiler": b"accepted",
                b"candidate.sha256": digest(candidate), b"build.binary.sha256": digest(tool.read_bytes())}
    if stale:
        expected.update({b"candidate.compiler": b"accepted", b"candidate.property": b"matches"})
    else:
        expected.update({b"original.property": b"matches", b"diff": b"empty"})
    for key, value in expected.items():
        if field(report, key) != value:
            raise ValueError(f"{key!r} differs from {value!r}")
    rows = [line for line in report.splitlines() if line.startswith(b"source.fnv1a64=")]
    wanted = []
    for name in frontend_regen.collect_units_many([root], source_root=work)[root]:
        body = (work / name).read_bytes()
        fingerprint = hash_text(body.decode("utf-8", "surrogateescape"))
        wanted.append(b"source.fnv1a64=%016x\t%d\t" % (fingerprint, len(body)) + name.encode())
    if rows != wanted or field(report, b"snapshot.sha256") != digest(b"\n".join(rows)):
        raise ValueError("the snapshot inventory disagrees with the staged files")
    return report


def consumer(work, builder, source, name, expected):
    run(work, [builder, source, name])
    output = run(work, [work / name])
    if output.splitlines() != expected:
        raise ValueError(f"{name} expected {expected!r}, got {output!r}")


def stage(work, source):
    for unit in frontend_regen.collect_units(source):
        destination = work / unit
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes((ROOT / unit).read_bytes())


def check_families(work, tool, builder):
    stage(work, FAMILY_CONSUMER)
    args = [FAMILIES, "LintFamily", "lint_all_families"]
    path = work / FAMILIES
    expected = path.read_bytes()
    full = b"[ LintFamLanguage, LintFamStyle, LintFamSemantic ]"
    short = b"[ LintFamLanguage, LintFamSemantic ]"
    if expected.count(full) != 1:
        raise ValueError("expected one complete LintFamily literal")
    stale = expected.replace(full, short)
    path.write_bytes(stale)
    consumer(work, builder, FAMILY_CONSUMER, "stale.exe", [b"language", b"semantic"])
    report = preview(work, tool, args, expected, stale=True, root=FAMILIES)
    first = stale.index(short)
    past = first + len(short)
    if field(report, b"original.body.bytes") != f"[{first},{past})".encode():
        raise ValueError("the repair does not select exactly the stale literal")
    edits = [line for line in report.splitlines() if line.startswith((b"+", b"-"))]
    if edits != [b"-" + short, b"+" + full]:
        raise ValueError(f"unexpected LintFamily edits {edits!r}")
    path.write_bytes(stale[:first] + edits[1][1:] + stale[past:])
    preview(work, tool, args, expected, root=FAMILIES)
    consumer(work, builder, FAMILY_CONSUMER, "repaired.exe", [b"language", b"style", b"semantic"])
    for offset in (first + 1, stale.index(b",", first) + 1, past - 1):
        marked = stale[:offset] + b" -- keep\r\n" + stale[offset:]
        path.write_bytes(marked)
        result = subprocess.run([tool, "--check", *args], cwd=work, capture_output=True, timeout=500)
        if (result.returncode != 2 or result.stdout or b"source edit refused" not in result.stderr
                or path.read_bytes() != marked):
            raise ValueError(f"comment at byte {offset} did not block the edit: {result.stderr[:800]!r}")


def exercise(work, tool, builder):
    stage(work, CONSUMER)
    host = work / HOST
    data = host.read_bytes()
    checked = preview(work, tool, PAIR, data)
    span = re.fullmatch(rb"\[(\d+),(\d+)\)", field(checked, b"original.body.bytes"))
    if span is None:
        raise ValueError("missing declaration block range")
    first, past = map(int, span.groups())
    if not 0 < first < past <= len(data):
        raise ValueError("invalid declaration block range")
    host.write_bytes(data[:first])
    generated = preview(work, tool, PAIR, data[:past], stale=True)
    added = b"\n".join(line[1:] for line in generated.split(b"\n") if line.startswith(b"+"))
    if added != data[first:past]:
        raise ValueError("the generated declarations differ from the checked-in block")
    host.write_bytes(data)
    if builder:
        consumer(work, builder, CONSUMER, "current.exe", [b"19", b"19"])
    marker = b"RuleMinimal, RuleCfg, "
    if data.count(marker) != 1:
        raise ValueError("expected the first two rules in the analyzer list")
    host.write_bytes(data.replace(marker, b"RuleCfg, "))
    repaired = preview(work, tool, SELECT, data, stale=True)
    if field(repaired, b"original.property") != b"mismatch at position 1":
        raise ValueError("the missing first rule was not detected")
    if builder:
        consumer(work, builder, CONSUMER, "drift.exe", [b"18", b"18"])
    host.write_bytes(data)
    dependency = work / "std/data.ouro"
    dependency.write_bytes(dependency.read_bytes() + b"\n")
    modified = preview(work, tool, PAIR, data)
    if field(modified, b"snapshot.sha256") == field(checked, b"snapshot.sha256"):
        raise ValueError("an import-only change was not recorded")
    return checked, generated, repaired


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tool", type=Path, required=True)
    parser.add_argument("--builder", type=Path, required=True)
    args = parser.parse_args()
    try:
        if os.name != "nt":
            raise ValueError("this check requires Windows x86-64")
        tool = args.tool.resolve(strict=True)
        builder = args.builder.resolve(strict=True)
        output = ROOT / "_build"
        output.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=output, prefix="enum-replay-") as directory:
            check_families(Path(directory) / "families", tool, builder)
            first = exercise(Path(directory) / "first", tool, builder)
            second = exercise(Path(directory) / "second", tool, None)
            if first != second:
                raise ValueError("independent preview reports differ")
    except (OSError, ValueError, subprocess.TimeoutExpired) as error:
        print(f"ENUM_LIST: FAIL {error}", file=sys.stderr)
        return 1
    print("ENUM_LIST: OK native list repair, comment retention, identical previews, import identity, counts 19 and 18")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
