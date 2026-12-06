#!/usr/bin/env python3
"""Verify recorded conversion calls with the offline reference and candidate."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import struct
import subprocess
import sys
import tempfile
import time
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path
from statistics import median
from typing import Sequence

from conversion_trace import BYTES, CORE, FAULTS, NAT, STR, TRACE_KIND, TraceQuery, iter_trace
from redundant_work_support import run_bounded
from repo_support import sha256_file


MAGIC = b"OUROCV1\n"
WIRE_BYTE_LIMIT = 256 * 1024 * 1024
ORACLE_OUTCOMES = ("equal", "unequal", "exhausted", "malformed")
CANDIDATE_OUTCOMES = ("equal", "unequal", "unsupported", "exhausted")
MALFORMED_ORACLE_CODE = ORACLE_OUTCOMES.index("malformed")
MAX_ORACLE_CODE = MALFORMED_ORACLE_CODE + len(FAULTS) - 1
CORE_INDEX = {name: index for index, (name, _) in enumerate(CORE)}
NODE_IDENTITIES = ("distinct_nodes", "same_node")
QUERY_PROFILE_ROW = struct.Struct("4B")
QUERY_PROFILE_ORACLE_OFFSET = 3
TIMED_MODES = ("reference", "candidate")
QUERY_LINE = re.compile(r"Q ([0-9]{1,7}) ([0-9]{1,2}) ([0-3])\n")
FOOTER = re.compile(r"DONE" + r" ([0-9]{1,7})" * 6 + r"\n")


@dataclass(frozen=True)
class ReplayInput:
    root_hex: str | None
    nodes: int
    queries: int
    trace_sha256: str
    wire_sha256: str
    wire_bytes: int
    query_profile: bytes


def node_record(tag: int, size: int, payload) -> bytes:
    prefix = struct.pack("<ciI", b"N", tag, size)
    if tag == NAT:
        return prefix
    if tag == STR:
        if payload is None:
            return prefix + b"\x00"
        return prefix + b"\x01" + bytes.fromhex(payload)
    if tag == BYTES:
        return prefix + bytes.fromhex(payload)
    # Constructor fields, concatenation fields and BigNat limbs are wire words.
    return prefix + struct.pack(f"<{size}I", *payload)


def encode_trace(trace: Path, binary: Path) -> ReplayInput:
    trace_digest = hashlib.sha256()
    wire_digest = hashlib.sha256()
    wire_bytes = 0
    query_profile = bytearray()

    def observe_query(query: TraceQuery) -> None:
        oracle = ORACLE_OUTCOMES.index(query.outcome)
        if query.fault is not None:
            oracle += FAULTS.index(query.fault)
        query_profile.extend(QUERY_PROFILE_ROW.pack(
            CORE_INDEX[query.left], CORE_INDEX[query.right], query.same_node, oracle))

    with binary.open("xb") as output:
        def write(data: bytes) -> None:
            nonlocal wire_bytes
            wire_bytes += len(data)
            if wire_bytes > WIRE_BYTE_LIMIT:
                raise ValueError(f"wire input exceeds {WIRE_BYTE_LIMIT} bytes")
            output.write(data)
            wire_digest.update(data)

        write(MAGIC)
        root_hex = None
        for record in iter_trace(trace, on_bytes=trace_digest.update, on_query=observe_query):
            kind = record[0]
            if kind == TRACE_KIND:
                root_hex = record[2]
            elif kind == "node":
                write(node_record(record[2], record[3], record[4]))
            elif kind == "query":
                ordinal = record[1]
                # The reader emits the typed event before yielding its query record.
                if len(query_profile) != ordinal * QUERY_PROFILE_ROW.size:
                    raise ValueError(f"trace event count differs at query {ordinal}")
                write(struct.pack("<c5I", b"Q", *record[3:]))
            elif kind == "complete":
                _, nodes, queries = record
                write(struct.pack("<cII", b"E", nodes, queries))
                return ReplayInput(root_hex, nodes, queries, trace_digest.hexdigest(),
                                   wire_digest.hexdigest(), wire_bytes, bytes(query_profile))
    raise ValueError("trace has no completion record")


def run_replay(executable: Path, mode: str, binary: Path, queries: int,
               timeout_s: float, memory_mib: int) -> tuple[str, int]:
    started = time.perf_counter_ns()
    result = run_bounded([str(executable), mode, str(binary)], cwd=Path.cwd(),
                         timeout_seconds=timeout_s, memory_mib=memory_mib,
                         max_output_bytes=4096 + (32 * queries if mode == "verify" else 0))
    elapsed_ns = time.perf_counter_ns() - started
    status, returncode = result["status"], result["returncode"]
    stderr = result["stderr"][:4096]
    if status != "ok" or returncode != 0:
        detail = f"\n{stderr.rstrip()}" if stderr else ""
        raise ValueError(f"{mode} replay {status} (exit {returncode}){detail}")
    if stderr:
        raise ValueError(f"{mode} replay produced unexpected stderr\n{stderr.rstrip()}")
    if not result["memory_enforced"] or not result["descendants_enforced"]:
        raise ValueError(f"{mode} replay ran without process limits")
    return result["stdout"], elapsed_ns


def check_footer(output: str, position: int, mode: str, trace: ReplayInput,
                 outcomes: tuple[int, ...]) -> None:
    footer = FOOTER.fullmatch(output, position)
    if footer is None:
        raise ValueError(f"{mode} replay has an invalid completion line or trailing data")
    counts = tuple(map(int, footer.groups()))
    expected = (trace.nodes, trace.queries, *outcomes)
    if counts != expected:
        raise ValueError(f"{mode} replay returned completion counts {counts}, expected {expected}")


def outcome_matrix() -> list[list[int]]:
    return [[0] * len(CANDIDATE_OUTCOMES) for _ in ORACLE_OUTCOMES]


def outcome_coverage(matrix: list[list[int]]) -> tuple[dict, tuple[int, ...]]:
    oracle = tuple(map(sum, matrix))
    candidate = tuple(map(sum, zip(*matrix, strict=True)))
    return {
        "queries": sum(candidate),
        "oracle": dict(zip(ORACLE_OUTCOMES, oracle, strict=True)),
        "candidate": dict(zip(CANDIDATE_OUTCOMES, candidate, strict=True)),
        "oracle_decisions": oracle[0] + oracle[1],
        "candidate_decisions": candidate[0] + candidate[1],
        "by_oracle": {outcome: dict(zip(CANDIDATE_OUTCOMES, row, strict=True))
                      for outcome, row in zip(ORACLE_OUTCOMES, matrix, strict=True)},
    }, candidate


def verification(output: str, trace: ReplayInput) -> tuple[dict, tuple[int, ...]]:
    if len(trace.query_profile) != trace.queries * QUERY_PROFILE_ROW.size:
        raise ValueError("trace query event count differs from completion")
    matrix = outcome_matrix()
    by_identity = [outcome_matrix() for _ in NODE_IDENTITIES]
    by_pair = defaultdict(outcome_matrix)
    output_offset = 0
    events = QUERY_PROFILE_ROW.iter_unpack(trace.query_profile)
    for ordinal, (left, right, same_node, captured_oracle_code) in enumerate(events, 1):
        row = QUERY_LINE.match(output, output_offset)
        if row is None:
            raise ValueError(f"verify replay has no valid row for query {ordinal}")
        reported_ordinal, oracle_code, candidate_code = map(int, row.groups())
        if reported_ordinal != ordinal or oracle_code > MAX_ORACLE_CODE:
            raise ValueError(f"verify replay returned invalid values for query {ordinal}")
        if oracle_code != captured_oracle_code:
            raise ValueError(f"verify replay oracle for query {ordinal} is {oracle_code}, captured {captured_oracle_code}")
        if candidate_code < 2 and candidate_code != oracle_code:
            raise ValueError(f"query {ordinal} disagrees (oracle {oracle_code}, candidate {candidate_code})")
        oracle_category = min(oracle_code, MALFORMED_ORACLE_CODE)
        matrix[oracle_category][candidate_code] += 1
        by_identity[same_node][oracle_category][candidate_code] += 1
        by_pair[left, right, same_node][oracle_category][candidate_code] += 1
        output_offset = row.end()
    coverage, counts = outcome_coverage(matrix)
    check_footer(output, output_offset, "verify", trace, counts)
    coverage["by_node_identity"] = {
        name: outcome_coverage(group)[0] for name, group in zip(NODE_IDENTITIES, by_identity, strict=True)
    }
    coverage["by_constructor_pair"] = [
        {"left": CORE[left][0], "right": CORE[right][0], "same_node": bool(same_node),
         **outcome_coverage(group)[0]}
        for (left, right, same_node), group in sorted(by_pair.items())
    ]
    return coverage, counts


def replay_trace(executable: Path, trace_path: Path, options: argparse.Namespace) -> dict:
    with tempfile.TemporaryDirectory(prefix="ouro-conversion-replay-") as temp_dir:
        binary = Path(temp_dir) / "input.bin"
        trace = encode_trace(trace_path, binary)

        def run(mode: str) -> tuple[str, int]:
            return run_replay(executable, mode, binary, trace.queries,
                              options.timeout, options.memory_mib)

        coverage, counts = verification(run("verify")[0], trace)
        report = {
            "trace": str(trace_path),
            "root_hex": trace.root_hex,
            "nodes": trace.nodes,
            "trace_sha256": trace.trace_sha256,
            "wire_sha256": trace.wire_sha256,
            "wire_bytes": trace.wire_bytes,
            "coverage": coverage,
        }
        if options.samples:
            pairs = []
            expected = {"reference": (0, 0, 0, 0), "candidate": counts}
            for sample in range(options.samples):
                order = TIMED_MODES if sample % 2 == 0 else TIMED_MODES[::-1]
                wall_ns = {}
                for mode in order:
                    output, elapsed_ns = run(mode)
                    check_footer(output, 0, mode, trace, expected[mode])
                    wall_ns[mode] = elapsed_ns
                pairs.append({"order": order, "wall_ns": wall_ns})
            report["paired_replay"] = {
                "scope": "Host wall time includes process startup, wire reconstruction, comparison and output capture.",
                "candidate_fallbacks": 0,
                "pairs": pairs,
                "median_wall_ns": {mode: median(pair["wall_ns"][mode] for pair in pairs)
                                   for mode in TIMED_MODES},
            }
        if sha256_file(binary) != trace.wire_sha256:
            raise ValueError("wire input changed during replay")
        return report


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.ArgumentDefaultsHelpFormatter)
    parser.add_argument("--replay", type=Path, required=True, help="offline replay executable")
    parser.add_argument("--trace", type=Path, action="append", required=True,
                        help="complete v1 trace, repeat for each root")
    parser.add_argument("--samples", type=int, default=0, help="timed process pairs per trace (0 to 20)")
    parser.add_argument("--timeout", type=float, default=30, help="seconds per replay process (up to 300)")
    parser.add_argument("--memory-mib", type=int, default=512, help="memory limit per replay process (32 to 1024 MiB)")
    options = parser.parse_args(argv)
    if not 0 <= options.samples <= 20:
        parser.error("--samples must be between 0 and 20")
    if not 0 < options.timeout <= 300:
        parser.error("--timeout must be positive and at most 300 seconds")
    if not 32 <= options.memory_mib <= 1024:
        parser.error("--memory-mib must be between 32 and 1024")
    subject = options.replay
    try:
        executable = options.replay.resolve(strict=True)
        if not executable.is_file() or (os.name == "nt" and executable.suffix.lower() in {".bat", ".cmd"}):
            raise ValueError("expected a replay executable file")
        executable_sha256 = sha256_file(executable)
        traces = []
        for trace_path in options.trace:
            subject = trace_path
            if not trace_path.is_file():
                raise ValueError("expected a trace file")
            traces.append(replay_trace(executable, trace_path, options))
        subject = executable
        if sha256_file(executable) != executable_sha256:
            raise ValueError("replay executable changed during the run")
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        print(f"conversion replay {subject}: {error}", file=sys.stderr)
        return 1
    print(json.dumps({
        "schema": "ouro-conversion-replay-v1",
        "replay": str(executable),
        "replay_sha256": executable_sha256,
        "limits": {"timeout_s": options.timeout, "memory_mib": options.memory_mib},
        "traces": traces,
    }, indent=2, sort_keys=True, allow_nan=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
