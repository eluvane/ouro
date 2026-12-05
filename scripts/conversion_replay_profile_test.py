#!/usr/bin/env python3
"""Check that replay coverage is bound to the captured query stream."""
from __future__ import annotations

from contextlib import redirect_stdout
from dataclasses import replace
from io import StringIO
import json
import sys
import unittest
from unittest.mock import patch

import conversion_trace as trace
import conversion_trace_replay as replay
from conversion_trace_selftest import CANDIDATE_COUNTS, ORACLE_COUNTS, TraceFixture, jsonl


QUERY_OUTPUT = "Q 1 0 0\nQ 2 1 1\nQ 3 2 3\nQ 4 3 2\nQ 5 0 2\n"


class ReplayProfileTests(TraceFixture):
    def test_driver_profiles_ordered_constructor_pairs_and_exact_node_identity(self):
        nodes, queries = self.rows[-1][1:]
        equal_query = self.rows[self.first_query]
        malformed_query = self.rows[self.first_query + 3]
        sort_ref = equal_query[5]
        duplicate_sort, fault, malformed = nodes + 1, nodes + 2, nodes + 3
        self.rows[-1:] = [
            ["node", duplicate_sort, *self.rows[sort_ref][2:]],
            ["node", fault, len(trace.FAULTS) - 1, 0, []],
            ["node", malformed, 2, 1, [fault]],
            ["query", queries + 1, *equal_query[2:6], duplicate_sort, equal_query[-1]],
            ["query", queries + 2, *malformed_query[2:5], malformed_query[6], malformed_query[5], malformed],
            ["complete", malformed, queries + 2],
        ]
        self.path.write_bytes(jsonl(self.rows))
        output = QUERY_OUTPUT + f"Q 6 0 2\nQ 7 {2 + len(trace.FAULTS)} 2\nDONE {malformed} 7 1 1 4 1\n"
        stdout = StringIO()
        with patch.object(replay, "run_replay", return_value=(output, 1)), redirect_stdout(stdout):
            code = replay.main(["--replay", sys.executable, "--trace", str(self.path)])
        self.assertEqual(code, 0)
        root = json.loads(stdout.getvalue())["traces"][0]
        self.assertEqual(root["root_hex"], self.rows[0][2])
        coverage = root["coverage"]
        self.assertEqual(coverage["queries"], 7)
        self.assertEqual(coverage["oracle"], dict(ORACLE_COUNTS, equal=3, malformed=2))
        self.assertEqual(coverage["candidate"], dict(CANDIDATE_COUNTS, unsupported=4))
        self.assertEqual(coverage["oracle_decisions"], 4)
        self.assertEqual(coverage["candidate_decisions"], 2)

        same = coverage["by_node_identity"]["same_node"]
        distinct = coverage["by_node_identity"]["distinct_nodes"]
        self.assertEqual((same["queries"], distinct["queries"]), (3, 4))
        self.assertEqual(same["by_oracle"]["exhausted"]["exhausted"], 1)
        self.assertEqual(distinct["by_oracle"]["malformed"]["unsupported"], 2)

        pairs = {(row["left"], row["right"], row["same_node"]): row for row in coverage["by_constructor_pair"]}
        self.assertEqual({pair: row["queries"] for pair, row in pairs.items()}, {
            ("CRel", "CRel", True): 1,
            ("CSort", "CSort", True): 2,
            ("CSort", "CSort", False): 2,
            ("CApp", "CSort", False): 1,
            ("CSort", "CApp", False): 1,
        })
        self.assertEqual(pairs["CSort", "CSort", True]["by_oracle"]["equal"]["equal"], 1)
        self.assertEqual(pairs["CSort", "CSort", False]["by_oracle"]["equal"]["unsupported"], 1)
        self.assertEqual(pairs["CSort", "CSort", False]["by_oracle"]["unequal"]["unequal"], 1)
        self.assertEqual(pairs["CRel", "CRel", True]["candidate_decisions"], 0)

    def test_verification_rejects_missing_extra_and_mismatched_rows(self):
        metadata = replay.encode_trace(self.path, self.work / "input.bin")
        footer = f"DONE {metadata.nodes} 5 1 1 2 1\n"
        for rows, diagnostic in (
            (QUERY_OUTPUT.removesuffix("Q 5 0 2\n"), "no valid row for query 5"),
            (QUERY_OUTPUT + "Q 6 0 2\n", "trailing data"),
            (QUERY_OUTPUT.replace("Q 2 1 1", "Q 1 1 1"), "invalid values for query 2"),
            (QUERY_OUTPUT.replace("Q 3 2 3", "Q 3 0 3"), "oracle for query 3 is 0, captured 2"),
            (QUERY_OUTPUT.replace("Q 4 3 2", "Q 4 4 2"), "oracle for query 4 is 4, captured 3"),
        ):
            with self.subTest(diagnostic=diagnostic), self.assertRaisesRegex(ValueError, diagnostic):
                replay.verification(rows + footer, metadata)

    def test_verification_requires_one_compact_event_per_query(self):
        metadata = replay.encode_trace(self.path, self.work / "input.bin")
        profile = metadata.query_profile
        self.assertEqual(len(profile), 4 * metadata.queries)
        output = QUERY_OUTPUT + f"DONE {metadata.nodes} 5 1 1 2 1\n"
        for invalid in (profile[:-4], profile + profile[-4:]):
            with self.subTest(size=len(invalid)), self.assertRaisesRegex(ValueError, "query event count"):
                replay.verification(output, replace(metadata, query_profile=invalid))

    def test_empty_trace_has_empty_profile(self):
        self.path.write_bytes(jsonl([self.rows[0], ["complete", 0, 0]]))
        metadata = replay.encode_trace(self.path, self.work / "input.bin")
        coverage, counts = replay.verification("DONE 0 0 0 0 0 0\n", metadata)
        self.assertEqual(counts, (0, 0, 0, 0))
        self.assertEqual(coverage["by_constructor_pair"], [])
        self.assertEqual(coverage["by_node_identity"]["same_node"]["queries"], 0)
        self.assertEqual(coverage["by_node_identity"]["distinct_nodes"]["queries"], 0)


if __name__ == "__main__":
    unittest.main()
