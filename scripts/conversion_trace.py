#!/usr/bin/env python3
"""Capture paired checker runs or analyze a saved conversion trace."""
from __future__ import annotations

import argparse
from array import array
from collections import Counter
from dataclasses import asdict, dataclass
from hashlib import sha256
import json
import os
from pathlib import Path, PureWindowsPath
import posixpath
import re
import stat
from subprocess import SubprocessError
import sys
from tempfile import TemporaryDirectory
from typing import TYPE_CHECKING

from redundant_work_support import run_bounded
from repo_support import decode_source_text, hash_json, read_json_object, sha256_bytes, sha256_file, write_json_atomic

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator, Sequence

ROOT = Path(__file__).resolve().parents[1]
ENTRY = "samples/bench/conversion/trace.ouro"
BUILD_RECEIPT = "conversion-trace-build.json"
TRACE_ENV = "OURO_CONVERSION_TRACE"
TRACE_ROOT_ENV = "OURO_CONVERSION_TRACE_ROOT"
TRACE_KIND = "ouro-conversion-trace"
REPORT_KIND = "ouro.conversion-trace-report.v1"
COVERAGE_KIND = "ouro.conversion-capture-coverage.v1"
COVERAGE_ENV = "OURO_CONVERSION_CAPTURE_STATS"
COVERAGE_FILE = "capture-coverage.json"
QUERY_ENV = ("OURO_CONVERSION_QUERY_START", "OURO_CONVERSION_QUERY_STRIDE", "OURO_CONVERSION_QUERY_LIMIT")
DEFAULT_SELECTION = (1, 1, 0)
MAX_COVERAGE_BYTES = 4096
MAX_NODES = MAX_QUERIES = 1_048_576
MAX_TRACE_BYTES = 256 * 1024 * 1024
MAX_RECORD_BYTES = 4 * 1024 * 1024
MAX_NODE_BYTES = 1024 * 1024
MAX_ROOT_BYTES = 32_768
MAX_NODE_DEPTH = 4096
MAX_DECLARATIONS = 65_536
MAX_LOG_BYTES = 1024 * 1024
MAX_SOURCE_BYTES = 64 * 1024 * 1024
MAX_FILE_BYTES = 16 * 1024 * 1024
MAX_SOURCE_FILES = 2_048
MAX_INT = 2**31 - 1
MAX_LIMB = 2**32 - 1
MAX_ORDINAL = 2**64 - 1
FNV_OFFSET = 0xCBF29CE484222325
FNV_PRIME = 0x100000001B3
STR, NAT, BYTES, CAT, BIG_NAT = -2, -4, -5, -6, -7
_NOT_NAT = -1
_OMITTED_NAT_VALUE = -2
HEX = re.compile(r"[0-9a-f]*")
SHA256 = re.compile(r"[0-9a-f]{64}")
FNV_HEX = re.compile(r"[0-9a-f]{16}")
CORE = (
    ("CRel", 1), ("CSort", 1), ("CPi", 2), ("CLam", 2), ("CApp", 2),
    ("CLetIn", 3), ("CConst", 1), ("CInd", 1), ("CConstruct", 3), ("CCase", 4),
    ("CFix", 5), ("CStrLit", 2), ("CStrBytes", 2),
)
ITEMS = (
    ("FDef", 3), ("FAxiom", 2), ("FInd", 1),
    ("FIntrinsic", 4), ("FExtern", 3), ("FRepresentation", 2),
)
MODES = ("CheckExactCore", "CheckSourceCore")
OUTCOMES = ("equal", "unequal", "malformed", "exhausted")
FAULTS = (
    "NormalizeNonFunction", "NormalizeCaseBranchCount", "NormalizeCaseScrutinee",
    "NormalizeCaseInductive", "NormalizeCaseParameters", "NormalizeCaseConstructor",
    "NormalizeCaseArguments", "NormalizeFixArgument", "NormalizeFixArity",
    "NormalizeUnreducedHead", "NormalizeStringBytes", "NormalizeStringArguments",
    "NormalizeUnresolvedLiteral", "NormalizeStringType",
)
# This order is the byte encoding used by the C observer's digest.
ORACLE_OUTCOMES = ("equal", "unequal", "exhausted", *FAULTS)
ORACLE_CODES = {name: code for code, name in enumerate(ORACLE_OUTCOMES)}


def require(condition: bool, message: str) -> None:
    if not condition:
        raise ValueError(message)


def integer(value: object, low: int, high: int) -> bool:
    return type(value) is int and low <= value <= high


def parse_int(value: str) -> int:
    require(len(value) <= 20, "trace integer is out of range")
    return int(value)


def hex_bytes(value: object, maximum: int) -> bool:
    return isinstance(value, str) and len(value) % 2 == 0 and len(value) <= 2 * maximum and HEX.fullmatch(value) is not None


@dataclass(frozen=True, slots=True)
class Owner:
    ordinal: int
    mode: str
    declaration_kind: str
    name_id: int | None
    name_node: int


@dataclass(frozen=True, slots=True)
class TraceQuery:
    owner: Owner | None
    left: str
    right: str
    outcome: str
    fault: str | None
    same_node: bool


class NodeIndex:
    def __init__(self) -> None:
        # Node IDs start at 1. Slot 0 is reserved and never needs a reference.
        self.tags = array("i", [0])
        self.wire_sizes = array("i", [0])
        self.first_child_ids = array("I", [0])
        self.nat_values = array("q", [_NOT_NAT])
        self.depths = array("H", [0])
        self.referenced = bytearray([1])
        self.owner_refs: dict[int, tuple[int, int]] = {}

    @property
    def count(self) -> int:
        return len(self.tags) - 1

    def add(self, row: list) -> None:
        require(len(row) == 5, "invalid node record")
        _, node_id, tag, size, payload = row
        require(integer(node_id, self.count + 1, MAX_NODES) and node_id == self.count + 1,
                "nonsequential node ID or node budget exceeded")
        require(integer(tag, BIG_NAT, MAX_INT) and integer(size, 0, MAX_INT), "invalid node tag or size")
        first_child_id = 0
        nat_value = _NOT_NAT
        depth = 1
        if tag >= 0 or tag == CAT:
            require((size == 2 if tag == CAT else size <= 64)
                    and isinstance(payload, list) and len(payload) == size
                    and all(integer(child, 1, self.count) for child in payload), "invalid node fields")
            first_child_id = payload[0] if size else 0
            for child in payload:
                depth = max(depth, self.depths[child] + 1)
                self.referenced[child] = 1
            require(depth <= MAX_NODE_DEPTH, "trace node depth budget exceeded")
            if tag == 0 and size == 0:
                nat_value = 0
            elif tag == 1 and size == 1:
                predecessor = self.nat_values[first_child_id]
                nat_value = predecessor + 1 if predecessor >= 0 else predecessor
        elif tag == NAT:
            require(payload is None, "invalid packed Nat payload")
            nat_value = size
        elif tag == BIG_NAT:
            require(1 <= size <= MAX_NODE_BYTES // 4 and isinstance(payload, list) and len(payload) == size
                    and all(integer(word, 0, MAX_LIMB) for word in payload)
                    and payload[-1] > 0 and (size > 1 or payload[0] > MAX_INT), "invalid BigNat limbs")
            # A multi-limb value can exceed the signed 64-bit index slot.
            nat_value = payload[0] if size == 1 else _OMITTED_NAT_VALUE
        elif tag in (BYTES, STR):
            require((tag == STR and size == 0 and payload is None)
                    or (hex_bytes(payload, MAX_NODE_BYTES) and len(payload) == 2 * size), "invalid byte payload")
        else:
            raise ValueError("unrecognized raw node tag")
        self.tags.append(tag)
        self.wire_sizes.append(size)
        self.first_child_ids.append(first_child_id)
        self.nat_values.append(nat_value)
        self.depths.append(depth)
        self.referenced.append(0)

    def constructor(self, ref: int, variants: tuple[tuple[str, int], ...], label: str) -> str:
        tag = self.tags[ref]
        require(0 <= tag < len(variants) and self.wire_sizes[ref] == variants[tag][1], f"invalid {label} constructor")
        return variants[tag][0]

    def owner(self, raw: object) -> Owner | None:
        if raw is None:
            return None
        require(isinstance(raw, list) and len(raw) == 3, "invalid declaration owner")
        ordinal, mode, item = raw
        require(integer(ordinal, 1, MAX_ORDINAL) and integer(mode, 1, self.count) and integer(item, 1, self.count),
                "invalid owner ordinal or reference")
        tag = self.tags[mode]
        require(0 <= tag < len(MODES) and self.wire_sizes[mode] == 0, "invalid CheckMode constructor")
        kind = self.constructor(item, ITEMS, "FileItem")
        name_node = self.first_child_ids[item]
        if kind == "FInd":
            require(self.tags[name_node] == 0 and self.wire_sizes[name_node] == 5, "invalid IndDecl constructor")
            name_node = self.first_child_ids[name_node]
        name_id = self.nat_values[name_node]
        require(name_id != _NOT_NAT, "declaration name is not a Nat")
        refs = (mode, item)
        previous = self.owner_refs.get(ordinal)
        if previous is None:
            require(len(self.owner_refs) < MAX_DECLARATIONS, "declaration group budget exceeded")
            self.owner_refs[ordinal] = refs
        else:
            require(previous == refs, f"conflicting declaration owner for ordinal {ordinal}")
        self.referenced[mode] = self.referenced[item] = 1
        return Owner(ordinal, MODES[tag], kind, name_id if name_id >= 0 else None, name_node)

    def outcome(self, ref: int) -> tuple[str, str | None]:
        tag, arity, child = self.tags[ref], self.wire_sizes[ref], self.first_child_ids[ref]
        if tag == 0 and arity == 1:
            bool_tag = self.tags[child]
            require(bool_tag in (0, 1) and self.wire_sizes[child] == 0, "invalid Normalized Bool payload")
            return ("equal" if bool_tag == 0 else "unequal"), None
        if tag == 1 and arity == 0:
            return "exhausted", None
        if tag == 2 and arity == 1:
            fault = self.tags[child]
            require(0 <= fault < len(FAULTS) and self.wire_sizes[child] == 0, "invalid NormalizeFault payload")
            return "malformed", FAULTS[fault]
        raise ValueError("invalid NormalizeResult constructor")

    def query(self, row: list, index: int) -> TraceQuery:
        require(len(row) == 8 and integer(row[1], index, index) and index <= MAX_QUERIES,
                "invalid query record, index or query budget")
        owner, fuel, env, left, right, result = row[2:]
        require(all(integer(ref, 1, self.count) for ref in (fuel, env, left, right, result)), "invalid query reference")
        require(self.nat_values[fuel] != _NOT_NAT, "query fuel is not a Nat")
        require(self.tags[env] == 0 and self.wire_sizes[env] == 2, "invalid CheckEnvironment constructor")
        left_kind = self.constructor(left, CORE, "left CoreTerm")
        right_kind = self.constructor(right, CORE, "right CoreTerm")
        outcome, fault = self.outcome(result)
        for ref in (fuel, env, left, right, result):
            self.referenced[ref] = 1
        return TraceQuery(self.owner(owner), left_kind, right_kind, outcome, fault, left == right)


def stat_identity(value: os.stat_result, *, include_ctime: bool = True) -> tuple[int, ...]:
    core = value.st_dev, value.st_ino, value.st_size, value.st_mtime_ns
    return (*core, value.st_ctime_ns) if include_ctime else core


def iter_trace(path: Path, *, expected_root: str | None = None,
               on_bytes: Callable[[bytes], None] | None = None,
               on_query: Callable[[TraceQuery], None] | None = None) -> Iterator[list]:
    """Yield checked trace records in file order.

    Call on_query with the decoded query and on_bytes with the raw line before
    yielding the record. Check EOF and file identity before yielding completion.
    """
    nodes = NodeIndex()
    queries = byte_count = line_number = 0
    initial = path.stat()
    require(stat.S_ISREG(initial.st_mode) and 0 < initial.st_size <= MAX_TRACE_BYTES, f"{path} has an invalid trace size or type")
    expected_hex = expected_root.encode("utf-8").hex() if expected_root is not None else None
    with path.open("rb") as stream:
        opened = os.fstat(stream.fileno())
        require(stat_identity(opened, include_ctime=False) == stat_identity(initial, include_ctime=False),
                f"{path} changed before trace reading")
        while raw := stream.readline(MAX_RECORD_BYTES + 1):
            line_number += 1
            byte_count += len(raw)
            final = False
            try:
                require(len(raw) <= MAX_RECORD_BYTES and byte_count <= MAX_TRACE_BYTES and raw.endswith(b"\n"),
                        "trace record is truncated or exceeds its byte budget")
                row = json.loads(raw.decode("ascii"), parse_int=parse_int)
                require(isinstance(row, list) and bool(row), "expected a record array")
                if line_number == 1:
                    require(len(row) == 3 and row[0] == TRACE_KIND and integer(row[1], 1, 1)
                            and (row[2] is None or hex_bytes(row[2], MAX_ROOT_BYTES)), "invalid trace header")
                    require(expected_hex is None or row[2] == expected_hex, "trace header root differs")
                elif row[0] == "node":
                    nodes.add(row)
                elif row[0] == "query":
                    queries += 1
                    query = nodes.query(row, queries)
                    if on_query is not None:
                        on_query(query)
                elif row[0] == "complete":
                    require(len(row) == 3 and integer(row[1], nodes.count, nodes.count)
                            and integer(row[2], queries, queries), "completion counts differ")
                    require(0 not in nodes.referenced, "trace contains nodes outside all queries")
                    require(not stream.read(1), "data follows the completion record")
                    require(byte_count == initial.st_size
                            and stat_identity(path.stat()) == stat_identity(initial)
                            and stat_identity(os.fstat(stream.fileno())) == stat_identity(opened),
                            "trace changed during reading")
                    final = True
                else:
                    raise ValueError("unrecognized trace record")
            except (RecursionError, ValueError) as error:
                raise ValueError(f"{path}:{line_number}: {error}") from error
            if on_bytes is not None:
                on_bytes(raw)
            yield row
            if final:
                return
    raise ValueError(f"{path}: missing completion record")


def counts(values: Counter[str], keys: Sequence[str]) -> dict[str, int]:
    return {key: values[key] for key in keys}


def readable_root(encoded: str | None) -> str | None:
    if encoded is None:
        return None
    try:
        decoded = bytes.fromhex(encoded).decode("utf-8")
    except UnicodeError:
        return None
    return decoded


def analyze_trace(path: Path, *, expected_root: str | None = None) -> dict:
    digest = sha256()
    owners: dict[Owner, Counter[str]] = {}
    unowned: Counter[str] = Counter()
    outcomes: Counter[str] = Counter()
    faults: Counter[str] = Counter()
    left_heads: Counter[str] = Counter()
    right_heads: Counter[str] = Counter()
    same_node_queries = 0
    outcome_digest = FNV_OFFSET

    def observe(query: TraceQuery) -> None:
        nonlocal outcome_digest, same_node_queries
        code = ORACLE_CODES[query.fault or query.outcome]
        outcome_digest = ((outcome_digest ^ code) * FNV_PRIME) & MAX_ORDINAL
        outcomes[query.outcome] += 1
        left_heads[query.left] += 1
        right_heads[query.right] += 1
        same_node_queries += query.same_node
        if query.fault is not None:
            faults[query.fault] += 1
        if query.owner is None:
            unowned[query.outcome] += 1
        else:
            owners.setdefault(query.owner, Counter())[query.outcome] += 1

    rows = iter_trace(path, expected_root=expected_root, on_bytes=digest.update, on_query=observe)
    header = next(rows)
    completion = header
    for row in rows:
        completion = row
    _, node_count, query_count = completion
    heads = [name for name, _ in CORE]
    ordered = sorted(owners, key=lambda owner: (owner.ordinal, owner.mode, owner.declaration_kind, owner.name_node))
    owner_ordinals = {owner.ordinal for owner in ordered}
    last_ordinal = max(owner_ordinals, default=0)
    return {
        "root": readable_root(header[2]), "root_hex": header[2], "trace_sha256": digest.hexdigest(),
        "outcome_digest": f"{outcome_digest:016x}",
        "node_count": node_count, "query_count": query_count, "outcomes": counts(outcomes, OUTCOMES),
        "malformed_faults": counts(faults, FAULTS), "same_term_node": same_node_queries,
        "head_counts": {"left": counts(left_heads, heads), "right": counts(right_heads, heads)},
        "unowned": {"query_count": sum(unowned.values()), "outcomes": counts(unowned, OUTCOMES)},
        "declaration_coverage": {
            "last_observed_ordinal": last_ordinal, "observed_invocations": len(owner_ordinals),
            "missing_ordinals_before_last_observed": last_ordinal - len(owner_ordinals),
            "total_invocations": None,
        },
        "declarations": [
            {**asdict(owner), "query_count": sum(owners[owner].values()), "outcomes": counts(owners[owner], OUTCOMES)}
            for owner in ordered
        ],
    }


def canonical_source_path(path: str) -> bool:
    if (path in ("", ".", "..") or path.startswith(("/", "../"))
            or any(char in path for char in ("\\", ":", "\0")) or posixpath.normpath(path) != path):
        return False
    return os.name != "nt" or all(not part.endswith((".", " ")) and not PureWindowsPath(part).is_reserved()
                                  for part in path.split("/"))


def resolve_source_import(source: str, spelling: str) -> str:
    relative = spelling.replace("\\", "/")
    path = posixpath.normpath(posixpath.join(posixpath.dirname(source), relative))
    require(relative and not relative.startswith("/") and ":" not in relative and "\0" not in relative
            and canonical_source_path(path), f"source import is outside the snapshot ({source}: {spelling!r})")
    return path


def source_root_name(root: Path) -> str:
    directory = ROOT.resolve(strict=True)
    lexical = Path(os.path.abspath(directory / root))
    require(lexical.is_relative_to(directory) and lexical.suffix == ".ouro",
            "the trace root must be a repository Ouro file")
    name = lexical.relative_to(directory).as_posix()
    require(canonical_source_path(name), f"invalid snapshot root path ({name!r})")
    resolved = lexical.resolve(strict=True)
    require(resolved.is_relative_to(directory) and resolved.is_file(), "the trace root must be a repository Ouro file")
    return name


def source_snapshot(root: str, *, source_dir: Path | None = None, copy_to: Path | None = None) -> dict:
    from frontend_regen import capture_unit_inputs
    from selfhost_module_cache import quoted_import_targets

    require(canonical_source_path(root), f"invalid snapshot root path ({root!r})")
    directory = (ROOT if source_dir is None else source_dir).resolve(strict=True)
    source_bytes = source_files = 0

    def read_source(path: Path) -> bytes:
        nonlocal source_bytes, source_files
        resolved = path.resolve(strict=True)
        require(resolved.is_relative_to(directory), f"source escapes the source directory ({path})")
        initial = resolved.stat()
        require(stat.S_ISREG(initial.st_mode), f"source is not a regular file ({path})")
        source_files += 1
        require(source_files <= MAX_SOURCE_FILES, "source closure file budget exceeded")
        budget = min(MAX_SOURCE_BYTES - source_bytes, MAX_FILE_BYTES)
        require(initial.st_size <= budget, f"source closure byte budget exceeded ({path})")
        with resolved.open("rb") as stream:
            opened = os.fstat(stream.fileno())
            require(stat_identity(opened, include_ctime=False) == stat_identity(initial, include_ctime=False),
                    f"source changed before reading ({path})")
            data = stream.read(budget + 1)
            require(len(data) <= budget, f"source closure byte budget exceeded ({path})")
            require(len(data) == opened.st_size and stat_identity(os.fstat(stream.fileno())) == stat_identity(opened)
                    and path.resolve(strict=True) == resolved and stat_identity(resolved.stat()) == stat_identity(initial),
                    f"source changed during reading ({path})")
        source_bytes += len(data)
        if copy_to is not None:
            target = copy_to / path.relative_to(directory)
            target.parent.mkdir(parents=True, exist_ok=True)
            with target.open("xb") as stream:
                stream.write(data)
        return data

    def parse_imports(data: bytes, path: str) -> list[str]:
        return quoted_import_targets(decode_source_text(data), path, resolve=resolve_source_import)

    try:
        closures, captured = capture_unit_inputs(
            [root], parse_bytes=parse_imports, source_root=directory, read_source=read_source)
    except SystemExit as error:
        raise ValueError(f"{root} import closure failed ({error})") from error
    ordered = closures[root]
    require(bool(ordered) and ordered[-1] == root and len(ordered) == len(set(ordered)), "incomplete source closure")
    sources = [{"path": name, "bytes": captured[name].bytes, "sha256": captured[name].sha256} for name in ordered]
    return {"sha256": hash_json(sources), "files": sources}


def valid_digest(value: object) -> bool:
    return isinstance(value, str) and SHA256.fullmatch(value) is not None


def build_provenance(baseline: Path, instrumented: Path) -> dict:
    require(baseline != instrumented and baseline.parent == instrumented.parent,
            "baseline and instrumented executables must be distinct and share a build receipt")
    receipt_path = baseline.parent / BUILD_RECEIPT
    require(receipt_path.is_file() and receipt_path.stat().st_size <= MAX_FILE_BYTES, f"invalid build receipt ({receipt_path})")
    receipt_sha = sha256_file(receipt_path)
    receipt = read_json_object(receipt_path)
    require(receipt_sha == sha256_file(receipt_path), "build receipt changed while reading")
    require(receipt.get("kind") == "ouro.conversion-trace-build.v1" and receipt.get("status") == "pass",
            "incomplete or unsupported trace build receipt")
    inputs = receipt.get("inputs")
    inputs_sha = receipt.get("inputs_sha256")
    require(isinstance(inputs, dict) and inputs.get("entry") == ENTRY and hash_json(inputs) == inputs_sha
            and all(valid_digest(inputs.get(key)) for key in ("compiler_sha256", "cc_sha256")),
            "trace build inputs differ from their receipt")
    binaries = receipt.get("binaries")
    emitted_sha = receipt.get("emitted_sha256")
    require(isinstance(binaries, dict) and valid_digest(emitted_sha), "missing trace build artifact identities")
    observed = {}
    for mode, image in (("baseline", baseline), ("instrumented", instrumented)):
        saved = binaries.get(mode)
        require(isinstance(saved, dict) and saved.get("path") == image.name
                and valid_digest(saved.get("generated_sha256")) and valid_digest(saved.get("sha256")),
                f"invalid {mode} build artifact record")
        image_sha = sha256_file(image)
        require(image_sha == saved["sha256"], f"{mode} binary differs from its build receipt")
        observed[mode] = {"path": str(image), "sha256": image_sha, "generated_sha256": saved["generated_sha256"]}
    require(observed["baseline"]["generated_sha256"] == emitted_sha
            and observed["instrumented"]["generated_sha256"] != emitted_sha
            and observed["baseline"]["sha256"] != observed["instrumented"]["sha256"],
            "build receipt does not identify a baseline and an instrumented image")
    evidence = {
        "entry": ENTRY, "receipt": str(receipt_path), "receipt_sha256": receipt_sha, "inputs_sha256": inputs_sha,
        "compiler_sha256": inputs["compiler_sha256"], "cc_sha256": inputs["cc_sha256"], "emitted_sha256": emitted_sha,
        "binaries": observed,
    }
    if "capture_coverage" in receipt:
        require(receipt["capture_coverage"] == COVERAGE_KIND, "unsupported capture coverage capability")
        evidence["capture_coverage"] = COVERAGE_KIND
    return evidence


def coverage_json_object(pairs: list[tuple[str, object]]) -> dict:
    fields = dict(pairs)
    require(len(fields) == len(pairs), "duplicate field in capture coverage sidecar")
    return fields


def verify_capture_coverage(path: Path, selection: tuple[int, int, int], summary: dict) -> dict:
    require(not path.is_symlink() and path.is_file(), f"missing or invalid capture coverage sidecar ({path})")
    with path.open("rb") as stream:
        data = stream.read(MAX_COVERAGE_BYTES + 1)
    require(0 < len(data) <= MAX_COVERAGE_BYTES, f"invalid capture coverage sidecar size ({path})")
    stats = json.loads(data.decode("ascii"), parse_int=parse_int, object_pairs_hook=coverage_json_object)
    require(isinstance(stats, dict) and stats.keys() == {
        "kind", "start", "stride", "limit", "queries", "recorded", "declarations", "outcomes", "digest",
        "recorded_outcomes", "recorded_digest",
    } and stats["kind"] == COVERAGE_KIND, "invalid capture coverage sidecar fields or kind")
    require(all(integer(stats[key], value, value) for key, value in zip(("start", "stride", "limit"), selection, strict=True)),
            "capture coverage selection differs from the request")
    queries, recorded, declarations = (stats[key] for key in ("queries", "recorded", "declarations"))
    require(integer(queries, 0, MAX_ORDINAL) and integer(recorded, 0, MAX_QUERIES)
            and integer(declarations, 0, MAX_ORDINAL), "invalid capture coverage totals")
    start, stride, limit = selection
    eligible = 0 if queries < start else (queries - start) // stride + 1
    expected = min(eligible, limit) if limit else eligible
    require(recorded == expected, "recorded query count differs from the requested sample")
    for key, total in (("outcomes", queries), ("recorded_outcomes", recorded)):
        values = stats[key]
        require(isinstance(values, list) and len(values) == len(ORACLE_OUTCOMES)
                and all(integer(value, 0, total) for value in values) and sum(values) == total,
                f"invalid capture coverage {key} totals")
    require(all(sampled <= full for sampled, full in zip(stats["recorded_outcomes"], stats["outcomes"], strict=True)),
            "sampled oracle counts exceed the population")
    for key in ("digest", "recorded_digest"):
        require(isinstance(stats[key], str) and FNV_HEX.fullmatch(stats[key]) is not None,
                f"invalid capture coverage {key}")
    trace_outcomes = [summary["outcomes"][outcome] for outcome in ORACLE_OUTCOMES[:3]]
    trace_outcomes.extend(summary["malformed_faults"][fault] for fault in FAULTS)
    trace_digest = summary["outcome_digest"]
    owners = summary["declaration_coverage"]
    require(owners["last_observed_ordinal"] <= declarations and owners["observed_invocations"] <= declarations,
            "observed declaration owners exceed the population")
    require(summary["query_count"] == recorded, "recorded query count differs from the trace")
    require(trace_outcomes == stats["recorded_outcomes"], "recorded oracle outcomes differ from the trace")
    require(trace_digest == stats["recorded_digest"], "recorded oracle digest differs from the trace")
    require(recorded != queries or stats["digest"] == trace_digest, "full capture oracle digest differs from the trace")
    return stats


def record_run(output: Path, mode: str, result: dict) -> dict:
    record = {key: result[key] for key in ("status", "returncode", "output_truncated")}
    for stream in ("stdout", "stderr"):
        data = result[stream]
        if isinstance(data, str):
            data = data.encode("utf-8")
        row = {"bytes": len(data), "sha256": sha256_bytes(data)}
        if len(data) <= MAX_LOG_BYTES:
            path = output / f"{mode}.{stream}"
            path.write_bytes(data)
            row["path"] = path.name
        record[stream] = row
    return record


def verify_run(mode: str, result: dict, record: dict, *, root: str | None = None) -> tuple[int, str, str]:
    require(result["output_truncated"] is False
            and all(record[stream]["bytes"] <= MAX_LOG_BYTES for stream in ("stdout", "stderr")),
            f"{mode} checker output exceeds the capture budget")
    code = result["returncode"]
    stdout, stderr = (data.decode("utf-8") if isinstance(data, bytes) else data
                      for data in (result["stdout"], result["stderr"]))
    require(type(code) is int, f"{mode} checker has no exit code")
    accepted = code == 0 and result["status"] == "ok" and stdout == "CHECK_OK\n" and not stderr
    refused = code == 1 and result["status"] == "failed" and not stdout and bool(stderr.strip()) and stderr.endswith("\n")
    require(accepted or refused, f"{mode} checker did not produce a canonical acceptance or refusal ({result['status']}, {code})")
    if refused and root is not None:
        final = stderr.splitlines()[-1]
        prefix = f"conversion trace: {root}: compiler rejected code="
        require(final.startswith(prefix) and re.fullmatch(r"[0-9]+ detail=[0-9]+", final[len(prefix):]) is not None,
                f"{mode} failed outside a compiler refusal ({final})")
    return code, stdout, stderr


def capture(root: Path, baseline: Path, instrumented: Path, output: Path, *,
            timeout: int = 120, memory_mib: int = 4096, require_queries: bool = False,
            query_start: int = 1, query_stride: int = 1, query_limit: int = 0) -> dict:
    selection = (query_start, query_stride, query_limit)
    for name, value, minimum in zip(("start", "stride", "limit"), selection, (1, 1, 0), strict=True):
        require(integer(value, minimum, MAX_ORDINAL), f"query-{name} must be an integer from {minimum} to {MAX_ORDINAL}")
    root_name = source_root_name(root)
    baseline = baseline.resolve(strict=True)
    instrumented = instrumented.resolve(strict=True)
    build = build_provenance(baseline, instrumented)
    coverage = build.get("capture_coverage") == COVERAGE_KIND
    require(coverage or selection == DEFAULT_SELECTION, "query sampling requires capture coverage from the build")
    output = output.resolve()
    output.mkdir(parents=True, exist_ok=False)
    trace_path = output / "trace.jsonl"
    coverage_path = output / COVERAGE_FILE
    report_path = output / "report.json"
    report = {
        "kind": REPORT_KIND, "status": "failed", "root": root_name, "source_closure": None, "build": build,
        "limits": {"timeout_s": timeout, "memory_mib": memory_mib, "trace_bytes": MAX_TRACE_BYTES,
                   "log_bytes_per_stream": MAX_LOG_BYTES, "require_queries": require_queries,
                   "query_start": query_start, "query_stride": query_stride, "query_limit": query_limit},
        "runs": {}, "trace": None,
    }
    results = {}
    try:
        with TemporaryDirectory(prefix=".source-", dir=output) as temporary:
            staged = Path(temporary)
            closure = source_snapshot(root_name, copy_to=staged)
            report["source_closure"] = closure
            require(source_snapshot(root_name, source_dir=staged) == closure, "staged source closure differs")
            arguments = ["--snapshot", root_name, *(file["path"] for file in closure["files"])]
            for mode, image in (("baseline", baseline), ("instrumented", instrumented)):
                env = {}
                if mode == "instrumented":
                    env.update({TRACE_ENV: str(trace_path), TRACE_ROOT_ENV: root_name})
                    if coverage:
                        env[COVERAGE_ENV] = str(coverage_path)
                        env.update(zip(QUERY_ENV, map(str, selection), strict=True))
                result = run_bounded([str(image), *arguments], staged, timeout_seconds=timeout,
                                     max_output_bytes=2 * MAX_LOG_BYTES, max_file_bytes=MAX_TRACE_BYTES,
                                     memory_mib=memory_mib, env=env,
                                     capture_bytes=True)
                record = record_run(output, mode, result)
                report["runs"][mode] = record
                results[mode] = verify_run(mode, result, record, root=root_name)
                require(source_snapshot(root_name, source_dir=staged) == closure,
                        f"staged source closure changed during the {mode} check")
                require(source_snapshot(root_name) == closure, f"source closure changed during the {mode} check")
                require(build_provenance(baseline, instrumented) == build,
                        f"build artifacts changed during the {mode} check")
        require(results["baseline"] == results["instrumented"], "baseline and instrumented checker output or exit differs")
        code = results["baseline"][0]
        report["checker_exit"] = code
        require(not trace_path.is_symlink(), "trace output is a symbolic link")
        if trace_path.exists():
            summary = analyze_trace(trace_path, expected_root=root_name)
            report["trace"] = {"path": trace_path.name, **summary}
            if coverage:
                population = verify_capture_coverage(coverage_path, selection, summary)
                report["population"] = population
                report["trace"]["declaration_coverage"]["total_invocations"] = population["declarations"]
            require(not require_queries or summary["query_count"] > 0, "required conversion queries are absent")
            report["status"] = "complete"
        else:
            require(not coverage and code == 1 and not require_queries, "required trace file is absent")
            report["status"] = "excluded"
            report["reason"] = "No trace file. Both compilers returned a matching refusal."
    except (OSError, ValueError, RuntimeError, SubprocessError) as error:
        report["error"] = str(error)
        write_json_atomic(report_path, report)
        raise
    write_json_atomic(report_path, report)
    return report


def positive_int(value: str) -> int:
    parsed = int(value)
    if parsed < 1:
        raise argparse.ArgumentTypeError("must be a positive integer")
    return parsed


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    capture_cli = commands.add_parser("capture", help="pair baseline and instrumented checks")
    capture_cli.add_argument("--root", type=Path, required=True)
    capture_cli.add_argument("--baseline", type=Path, required=True)
    capture_cli.add_argument("--instrumented", type=Path, required=True)
    capture_cli.add_argument("--out", type=Path, required=True)
    capture_cli.add_argument("--timeout", type=positive_int, default=120)
    capture_cli.add_argument("--memory-mib", type=positive_int, default=4096)
    capture_cli.add_argument("--require-queries", action="store_true")
    capture_cli.add_argument("--query-start", type=int, default=1, help="first eligible query ordinal")
    capture_cli.add_argument("--query-stride", type=int, default=1, help="interval between eligible queries")
    capture_cli.add_argument("--query-limit", type=int, default=0, help="maximum recorded queries, or 0 without a limit")
    analyze_cli = commands.add_parser("analyze", help="validate and count records in a persisted trace")
    analyze_cli.add_argument("trace", type=Path)
    analyze_cli.add_argument("--out", type=Path)
    args = parser.parse_args(argv)
    try:
        if args.command == "capture":
            report = capture(args.root, args.baseline, args.instrumented, args.out,
                             timeout=args.timeout, memory_mib=args.memory_mib, require_queries=args.require_queries,
                             query_start=args.query_start, query_stride=args.query_stride, query_limit=args.query_limit)
            selected = report["trace"]["query_count"] if report["trace"] is not None else 0
            total = report.get("population", {}).get("queries", "unknown")
            print(f"CONVERSION_TRACE {report['status']} selected={selected} total={total} report={args.out / 'report.json'}")
        else:
            path = args.trace.resolve(strict=True)
            summary = {"kind": "ouro.conversion-trace-analysis.v1", "path": str(path), **analyze_trace(path)}
            if args.out is None:
                print(json.dumps(summary, indent=2, sort_keys=True))
            else:
                require(args.out.resolve() != path, "analysis output cannot replace the trace")
                write_json_atomic(args.out, summary)
    except (OSError, ValueError, RuntimeError, SubprocessError) as error:
        print(f"CONVERSION_TRACE failed ({error})", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
