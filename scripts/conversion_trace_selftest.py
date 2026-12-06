#!/usr/bin/env python3
"""Offline trace and replay tests using a synthetic corpus."""
from __future__ import annotations

import argparse
from contextlib import redirect_stderr, redirect_stdout
from copy import deepcopy
from hashlib import sha256
from io import StringIO
import json
from pathlib import Path
import struct
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import conversion_trace as trace
import conversion_trace_replay as replay


SYNTHETIC_ROOT = "synthetic/replay-selftest.ouro"
ORACLE_COUNTS = {"equal": 2, "unequal": 1, "exhausted": 1, "malformed": 1}
CANDIDATE_COUNTS = {"equal": 1, "unequal": 1, "unsupported": 2, "exhausted": 1}


def synthetic_records() -> list[list]:
    rows = [["ouro-conversion-trace", 1, SYNTHETIC_ROOT.encode("utf-8").hex()]]

    def node(tag, size, payload):
        ref = len(rows)
        rows.append(["node", ref, tag, size, payload])
        return ref

    tag_zero = node(0, 0, [])
    tag_one = node(1, 0, [])
    zero = node(-4, 0, None)
    one = node(-4, 1, None)
    fuel = node(-4, 64, None)
    sort_zero = node(1, 1, [zero])
    sort_one = node(1, 1, [one])
    open_term = node(0, 1, [zero])
    bad_application = node(4, 2, [sort_zero, sort_zero])
    environment = node(0, 2, [tag_zero, tag_zero])
    equal = node(0, 1, [tag_zero])
    unequal = node(0, 1, [tag_one])
    malformed = node(2, 1, [tag_zero])
    axiom = node(1, 2, [one, sort_zero])
    owner = [1, tag_one, axiom]
    seal = ["complete", len(rows) - 1, 5]
    rows.extend([
        ["query", 1, owner, fuel, environment, sort_zero, sort_zero, equal],
        ["query", 2, owner, fuel, environment, sort_zero, sort_one, unequal],
        ["query", 3, None, zero, environment, sort_zero, sort_zero, tag_one],
        ["query", 4, None, fuel, environment, bad_application, sort_zero, malformed],
        ["query", 5, None, fuel, environment, open_term, open_term, equal],
        seal,
    ])
    return rows


def jsonl(rows: list[list]) -> bytes:
    return "".join(json.dumps(row) + "\n" for row in rows).encode("ascii")


class TraceFixture(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory(prefix="ouro-conversion-selftest-")
        self.addCleanup(temporary.cleanup)
        self.work = Path(temporary.name)
        self.path = self.work / "synthetic.jsonl"
        self.rows = synthetic_records()
        self.first_query = next(index for index, row in enumerate(self.rows) if row[0] == "query")
        self.path.write_bytes(jsonl(self.rows))


class TraceReaderTests(TraceFixture):
    def test_typed_queries_and_completion(self):
        observed = []
        rows = list(trace.iter_trace(self.path, expected_root=SYNTHETIC_ROOT, on_query=observed.append))
        self.assertEqual(rows, self.rows)
        owner = observed[0].owner
        self.assertIsNotNone(owner)
        self.assertEqual((owner.ordinal, owner.mode, owner.declaration_kind, owner.name_id),
                         (1, "CheckSourceCore", "FAxiom", 1))
        self.assertEqual(observed, [
            trace.TraceQuery(owner, "CSort", "CSort", "equal", None, True),
            trace.TraceQuery(owner, "CSort", "CSort", "unequal", None, False),
            trace.TraceQuery(None, "CSort", "CSort", "exhausted", None, True),
            trace.TraceQuery(None, "CApp", "CSort", "malformed", "NormalizeNonFunction", False),
            trace.TraceQuery(None, "CRel", "CRel", "equal", None, True),
        ])
        summary = trace.analyze_trace(self.path, expected_root=SYNTHETIC_ROOT)
        self.assertEqual(summary["outcomes"], ORACLE_COUNTS)
        self.assertEqual(summary["unowned"]["query_count"], 3)
        self.assertEqual(summary["declarations"][0]["query_count"], 2)

    def test_rejects_bad_completion_and_truncated_stream(self):
        nodes, queries = self.rows[-1][1:]
        corruptions = (
            ("missing", jsonl(self.rows[:-1]), "missing completion record"),
            ("truncated", jsonl(self.rows)[:-1], "truncated"),
            ("trailing", jsonl([*self.rows, self.rows[1]]), "data follows"),
            ("zero node count", jsonl([*self.rows[:-1], ["complete", 0, queries]]), "completion counts"),
            ("zero query count", jsonl([*self.rows[:-1], ["complete", nodes, 0]]), "completion counts"),
            ("malformed count", jsonl([*self.rows[:-1], ["complete", nodes, str(queries)]]), "completion counts"),
        )
        for label, data, diagnostic in corruptions:
            with self.subTest(label=label), self.assertRaisesRegex(ValueError, diagnostic):
                self.path.write_bytes(data)
                list(trace.iter_trace(self.path))

    def test_empty_trace_requires_a_matching_typed_trailer(self):
        header = self.rows[0]
        self.path.write_bytes(jsonl([header, ["complete", 0, 0]]))
        self.assertEqual(trace.analyze_trace(self.path)["query_count"], 0)
        self.path.write_bytes(jsonl([header, ["complete", 0, False]]))
        with self.assertRaisesRegex(ValueError, "completion counts"):
            list(trace.iter_trace(self.path))

    def test_rejects_reordered_records_and_invalid_references(self):
        query = self.rows[self.first_query]
        nodes, queries = self.rows[-1][1:]
        for label, index, field, value, diagnostic in (
            ("skipped node", 1, 1, 2, "nonsequential node ID"),
            ("future child", query[4], 4, [1, nodes + 1], "invalid node fields"),
            ("missing query target", self.first_query, 5, 0, "invalid query reference"),
            ("out of order query", self.first_query, 1, queries, "invalid query record"),
        ):
            with self.subTest(label=label), self.assertRaisesRegex(ValueError, diagnostic):
                rows = deepcopy(self.rows)
                rows[index][field] = value
                self.path.write_bytes(jsonl(rows))
                list(trace.iter_trace(self.path))

    def test_rejects_false_tag_with_fields(self):
        query = self.rows[self.first_query + 1]
        false_result = self.rows[query[-1]]
        false_result[-1] = [query[5]]
        self.path.write_bytes(jsonl(self.rows))
        with self.assertRaisesRegex(ValueError, "invalid Normalized Bool payload"):
            list(trace.iter_trace(self.path))

    def test_rejects_invalid_owner(self):
        query = self.rows[self.first_query]
        ordinal, mode, item = query[2]
        for owner, diagnostic in (
            ([0, mode, item], "invalid owner ordinal"),
            ([ordinal, mode, 0], "invalid owner ordinal or reference"),
            ([ordinal, query[5], item], "invalid CheckMode constructor"),
            ([ordinal, mode, query[5]], "invalid FileItem constructor"),
        ):
            with self.subTest(owner=owner), self.assertRaisesRegex(ValueError, diagnostic):
                query[2] = owner
                self.path.write_bytes(jsonl(self.rows))
                list(trace.iter_trace(self.path))

    def test_rejects_root_mismatch(self):
        with self.assertRaisesRegex(ValueError, "trace header root differs"):
            list(trace.iter_trace(self.path, expected_root="synthetic/other.ouro"))


class ReplayDriverTests(TraceFixture):
    def test_binary_encoding_binds_hashes_and_trailer(self):
        binary = self.work / "input.bin"
        metadata = replay.encode_trace(self.path, binary)
        wire = binary.read_bytes()
        nodes, queries = self.rows[-1][1:]
        self.assertTrue(wire.startswith(b"OUROCV1\n"))
        self.assertTrue(wire.endswith(struct.pack("<cII", b"E", nodes, queries)))
        self.assertEqual((metadata.nodes, metadata.queries, metadata.wire_bytes), (nodes, queries, len(wire)))
        self.assertEqual(metadata.root_hex, self.rows[0][2])
        self.assertEqual(metadata.trace_sha256, sha256(self.path.read_bytes()).hexdigest())
        self.assertEqual(metadata.wire_sha256, sha256(wire).hexdigest())

    def test_verification_preserves_every_outcome(self):
        metadata = replay.encode_trace(self.path, self.work / "input.bin")
        output = "Q 1 0 0\nQ 2 1 1\nQ 3 2 3\nQ 4 3 2\nQ 5 0 2\n"
        output += f"DONE {metadata.nodes} 5 1 1 2 1\n"
        coverage, counts = replay.verification(output, metadata)
        self.assertEqual(counts, (1, 1, 2, 1))
        self.assertEqual(coverage["candidate_decisions"], 2)
        self.assertEqual(coverage["oracle"], ORACLE_COUNTS)
        self.assertEqual(coverage["candidate"], CANDIDATE_COUNTS)
        self.assertEqual(coverage["by_oracle"]["equal"]["unsupported"], 1)
        self.assertEqual(coverage["by_oracle"]["malformed"]["unsupported"], 1)
        self.assertEqual(coverage["by_oracle"]["exhausted"]["exhausted"], 1)

        for damaged, diagnostic in (
            (output.replace("Q 2 1 1", "Q 2 1 0"), "query 2 disagrees"),
            (output.replace("Q 2 1 1", "Q 3 1 1"), "invalid values for query 2"),
            (output.replace(" 5 1 1 2 1\n", " 5 1 1 1 2\n"), "completion counts"),
            (output + "Q 6 0 0\n", "trailing data"),
        ):
            with self.subTest(diagnostic=diagnostic), self.assertRaisesRegex(ValueError, diagnostic):
                replay.verification(damaged, metadata)

    def test_driver_rejects_incomplete_trace_before_starting_replay(self):
        self.path.write_bytes(jsonl(self.rows[:-1]))
        stdout, stderr = StringIO(), StringIO()
        with (patch.object(replay, "run_replay") as run, redirect_stdout(stdout), redirect_stderr(stderr)):
            code = replay.main(["--replay", sys.executable, "--trace", str(self.path)])
        self.assertEqual(code, 1)
        run.assert_not_called()
        self.assertEqual(stdout.getvalue(), "")
        self.assertIn("missing completion record", stderr.getvalue())


class NativeReplayTests(TraceFixture):
    executable: Path

    def driver(self):
        return subprocess.run(
            [sys.executable, "-B", str(Path(replay.__file__)), "--replay", str(self.executable),
             "--trace", str(self.path), "--timeout", "10"],
            capture_output=True, text=True, encoding="utf-8", timeout=30,
        )

    def test_built_host_decisions_and_canonical_mismatch(self):
        valid = self.driver()
        self.assertEqual(valid.returncode, 0, valid.stderr)
        coverage = json.loads(valid.stdout)["traces"][0]["coverage"]
        self.assertEqual(coverage["oracle"], ORACLE_COUNTS)
        self.assertEqual(coverage["candidate"], {"equal": 2, "unequal": 1, "unsupported": 1, "exhausted": 1})
        local = next(row for row in coverage["by_constructor_pair"]
                     if row["left"] == row["right"] == "CRel")
        self.assertEqual(local["by_oracle"]["equal"]["equal"], 1)

        first, second = self.rows[self.first_query:self.first_query + 2]
        first[-1] = second[-1]
        self.path.write_bytes(jsonl(self.rows))
        mismatch = self.driver()
        self.assertEqual(mismatch.returncode, 1, mismatch.stderr)
        self.assertEqual(mismatch.stdout, "")
        self.assertIn("captured=1 reference=0", mismatch.stderr)
        self.assertIn("reference result changed", mismatch.stderr)

    def test_built_host_rejects_invalid_wire_records(self):
        binary = self.work / "input.bin"
        metadata = replay.encode_trace(self.path, binary)
        wire = binary.read_bytes()
        trailer_bytes = struct.calcsize("<cII")
        query_bytes = struct.calcsize("<c5I")
        first_query = len(wire) - trailer_bytes - metadata.queries * query_bytes
        query = wire[first_query:first_query + query_bytes]
        self.assertTrue(query.startswith(b"Q"))
        sort_ref = self.rows[self.first_query][5]
        bad_result = struct.pack("<ciII", b"N", 0, 1, sort_ref)
        bad_query = query[:-4] + struct.pack("<I", metadata.nodes + 1)

        for damaged, diagnostic in (
            (wire[:-trailer_bytes], "truncated input"),
            (wire[:-1], "truncated input"),
            (wire + b"N", "invalid end of stream"),
            (wire[:-4] + struct.pack("<I", 0), "trailer count mismatch"),
            (wire[:first_query + 1] + struct.pack("<I", 0) + wire[first_query + 5:], "invalid node reference"),
            (wire[:first_query] + bad_result + bad_query, "invalid NormalizeResult Bool"),
        ):
            with self.subTest(diagnostic=diagnostic):
                binary.write_bytes(damaged)
                result = replay.run_bounded([str(self.executable), "verify", str(binary)],
                                            cwd=self.work, timeout_seconds=10)
                self.assertEqual(result["returncode"], 1, result)
                self.assertIn(diagnostic, result["stderr"])


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--replay", type=Path, help="built offline replay executable")
    options = parser.parse_args()
    loader = unittest.TestLoader()
    suite = unittest.TestSuite(loader.loadTestsFromTestCase(case) for case in (TraceReaderTests, ReplayDriverTests))
    if options.replay is not None:
        NativeReplayTests.executable = options.replay.resolve()
        suite.addTests(loader.loadTestsFromTestCase(NativeReplayTests))
    return 0 if unittest.TextTestRunner(verbosity=2).run(suite).wasSuccessful() else 1


if __name__ == "__main__":
    raise SystemExit(main())
