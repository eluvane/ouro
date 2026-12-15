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
CODEC = ["--codec", *SELECT, "analyzer_rule_count", "analyzer_rule"]
RULE_NAMES = (
    "RuleMinimal", "RuleCfg", "RuleDataflow", "RuleEffects", "RuleTaint", "RuleSemantic",
    "RuleComplexity", "RuleAbi", "RuleContracts", "RuleFormat", "RuleArchitecture", "RuleDeadcode",
    "RuleDuplication", "RuleApiSurface", "RuleTrust", "RuleSuppressions", "RuleCapability", "RuleExtract",
    "RuleMatch",
)
UNKNOWN_NAMES = ("", "ruleminimal", "RuleAbi ", "RuleMissing")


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


def consumer(work, builder, source, name, expected, arguments=()):
    run(work, [builder, source, name])
    output = run(work, [work / name, *arguments])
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


def byte_span(report, key):
    match = re.fullmatch(rb"\[(\d+),(\d+)\)", field(report, key))
    if match is None:
        raise ValueError(f"invalid {key!r} in the preview")
    return tuple(map(int, match.groups()))


def insert_preview(work, tool, args, before, expected):
    host = work / HOST
    host.write_bytes(before)
    report = preview(work, tool, args, expected, stale=True)
    first, past = byte_span(report, b"original.body.bytes")
    edits = [line for line in report.split(b"\n") if line.startswith((b"+", b"-"))]
    if first != past or not 0 < first <= len(before) or not edits or any(line.startswith(b"-") for line in edits):
        raise ValueError("the declaration preview must contain a single insertion")
    added = b"\n".join(line[1:] for line in edits)
    if byte_span(report, b"candidate.body.bytes") != (first, first + len(added)):
        raise ValueError("the reported insertion range disagrees with the diff")
    applied = before[:first] + added + before[first:]
    if applied != expected:
        raise ValueError("the generated declarations differ from the checked-in bytes")
    host.write_bytes(applied)
    return report


def analyzer_consumer(work, builder, name, rows):
    count = str(len(rows)).encode()
    parsed = [str(n).encode() for n in range(1, len(RULE_NAMES) + 1)]
    expected = [count, count, *rows, b"end", *parsed, *([b"unknown"] * len(UNKNOWN_NAMES))]
    consumer(work, builder, CONSUMER, name, expected, (*RULE_NAMES, *UNKNOWN_NAMES))


def reject_codec(work, tool, source):
    host = work / HOST
    host.write_bytes(source)
    result = subprocess.run([tool, "--check", *CODEC], cwd=work, capture_output=True, timeout=500)
    if (result.returncode != 2 or result.stdout or b"target mismatch" not in result.stderr
            or host.read_bytes() != source):
        raise ValueError(f"expected a codec name conflict and an untouched root: {result.stderr[:800]!r}")


def check_codec_drift(work, tool, builder, data, pair_end, codec_end, rows):
    parse_start = data.index(b"def analyzer_rule_parse ", pair_end, codec_end)
    fold_start = data.index(b"def analyzer_rule_fold ", parse_start, codec_end)
    serialize_end = data.rindex(b";", pair_end, parse_start) + 1
    parse_end = data.rindex(b";", parse_start, fold_start) + 1
    reject_codec(work, tool, data[:serialize_end])
    reordered = data[:serialize_end] + data[parse_end:codec_end] + data[serialize_end:parse_end] + data[codec_end:]
    reject_codec(work, tool, reordered)
    reject_codec(work, tool, data[:pair_end] + b"\n\ndef analyzer_rule_fold : Nat := 0;\n")
    branch = b'| RuleMinimal => "RuleMinimal"'
    block = data[pair_end:codec_end]
    if block.count(branch) != 1:
        raise ValueError("expected one serializer branch for RuleMinimal")
    damaged = data[:pair_end] + block.replace(branch, b'| RuleMinimal => "WrongMinimal"') + data[codec_end:]
    reject_codec(work, tool, damaged)
    analyzer_consumer(work, builder, "wrong-label.exe", [b"1 WrongMinimal", *rows[1:]])


def exercise(work, tool, builder):
    stage(work, CONSUMER)
    host = work / HOST
    data = host.read_bytes()
    checked = preview(work, tool, PAIR, data)
    codec = preview(work, tool, CODEC, data)
    first, pair_end = byte_span(checked, b"original.body.bytes")
    _, codec_end = byte_span(codec, b"original.body.bytes")
    if not 0 < first < pair_end < codec_end <= len(data) or field(codec, b"rule") != b"enum-codec-and-fold.v1":
        raise ValueError("invalid analyzer codec declaration block")
    generated_pair = insert_preview(work, tool, PAIR, data[:first], data[:pair_end])
    generated_codec = insert_preview(work, tool, CODEC, data[:first], data[:codec_end])
    upgraded = insert_preview(work, tool, CODEC, data[:pair_end] + data[codec_end:], data)
    if preview(work, tool, CODEC, data) != codec:
        raise ValueError("applying the codec preview did not reproduce the original report")
    rows = [f"{position} {label}".encode() for position, label in enumerate(RULE_NAMES, 1)]
    if builder:
        analyzer_consumer(work, builder, "current.exe", rows)
        check_codec_drift(work, tool, builder, data, pair_end, codec_end, rows)
    marker = b"RuleMinimal, RuleCfg, "
    if data.count(marker) != 1:
        raise ValueError("expected the first two rules in the analyzer list")
    host.write_bytes(data.replace(marker, b"RuleCfg, "))
    repaired = preview(work, tool, SELECT, data, stale=True)
    if field(repaired, b"original.property") != b"mismatch at position 1":
        raise ValueError("the missing first rule was not detected")
    if builder:
        analyzer_consumer(work, builder, "drift.exe", rows[1:])
    host.write_bytes(data)
    dependency = work / "std/data.ouro"
    dependency.write_bytes(dependency.read_bytes() + b"\n")
    modified = preview(work, tool, CODEC, data)
    if field(modified, b"snapshot.sha256") == field(codec, b"snapshot.sha256"):
        raise ValueError("an import-only change was not recorded")
    return checked, generated_pair, codec, generated_codec, upgraded, repaired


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
    print("ENUM_LIST: OK native list repair, codec replay, conflict checks, ordered fold, labels and parse results")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
