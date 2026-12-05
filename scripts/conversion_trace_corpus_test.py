"""Exercise corpus selection, replay evidence and source archives offline."""
from __future__ import annotations

from contextlib import ExitStack, redirect_stdout
from io import StringIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from zipfile import ZipFile

import conversion_trace as trace
import conversion_trace_corpus as corpus
import conversion_trace_replay as replay
from conversion_capture_test import coverage_stats, oracle_digest
from conversion_trace_selftest import jsonl
from repo_support import sha256_file


CODES = (0, 3, 1, 16, 2, 0, 1)


def trace_records(root: str, codes: tuple[int, ...]) -> bytes:
    nodes, queries = [], []

    def node(tag, size, payload):
        ref = len(nodes) + 1
        nodes.append(["node", ref, tag, size, payload])
        return ref

    fuel = node(trace.NAT, 12, None)
    env = node(0, 2, [fuel, fuel])
    sort = node(1, 1, [fuel])
    for index, code in enumerate(codes, 1):
        if code < 2:
            verdict = node(0, 1, [node(code, 0, [])])
        elif code == 2:
            verdict = node(1, 0, [])
        else:
            verdict = node(2, 1, [node(code - 3, 0, [])])
        queries.append(["query", index, None, fuel, env, sort, sort, verdict])
    return jsonl([[trace.TRACE_KIND, 1, root.encode().hex()], *nodes, *queries,
                  ["complete", len(nodes), len(queries)]])


class CorpusTests(unittest.TestCase):
    def setUp(self):
        resources = ExitStack()
        self.addCleanup(resources.close)
        self.work = Path(resources.enter_context(TemporaryDirectory(prefix="ouro-conversion-corpus-test-"))).resolve()
        self.repo = self.work / "repo"
        self.root = "compiler/lexer.ouro"
        self.sources = {
            self.root: b'import "../values.ouro";\n',
            "compiler/core.ouro": b'import "../values.ouro";\n',
            "values.ouro": b"-- Shared bytes\r\n",
        }
        for name, data in self.sources.items():
            path = self.repo / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        self.tools = {name: self.work / name for name in ("baseline", "instrumented", "replay")}
        self.evidence = {"capture_coverage": trace.COVERAGE_KIND, "replay_sha256": "0" * 64}
        self.full_codes = CODES
        self.selections = []
        self.recorded = {}
        self.change_capture = None
        self.after_replay = None
        resources.enter_context(patch.object(trace, "ROOT", self.repo))
        resources.enter_context(patch.object(corpus, "build_images", return_value=(self.tools, self.evidence)))
        resources.enter_context(patch.object(trace, "capture", side_effect=self.capture))
        resources.enter_context(patch.object(corpus, "replay_trace", side_effect=self.replay))

    def capture(self, root, baseline, instrumented, directory, *, query_start, query_stride, query_limit, **options):
        self.assertEqual((baseline, instrumented), (self.tools["baseline"], self.tools["instrumented"]))
        self.assertTrue(options["require_queries"])
        root = root.as_posix()
        selection = (query_start, query_stride, query_limit)
        self.selections.append(selection)
        codes = CODES[query_start - 1::query_stride][:query_limit or None]
        directory.mkdir(parents=True, exist_ok=False)
        path = directory / "trace.jsonl"
        path.write_bytes(trace_records(root, codes))
        summary = trace.analyze_trace(path, expected_root=root)
        self.recorded[path] = codes, summary["node_count"]
        check = {"status": "ok", "returncode": 0, "output_truncated": False, "stdout": b"CHECK_OK\n", "stderr": b""}
        report = {
            "status": "complete", "checker_exit": 0,
            "source_closure": trace.source_snapshot(root),
            "build": {key: value for key, value in self.evidence.items() if key != "replay_sha256"},
            "runs": {mode: trace.record_run(directory, mode, check) for mode in ("baseline", "instrumented")},
            "trace": {"path": path.name, **summary},
        }
        if "capture_coverage" in self.evidence:
            stats = coverage_stats(self.full_codes, codes, selection, declarations=5)
            sidecar = directory / trace.COVERAGE_FILE
            sidecar.write_text(json.dumps(stats), encoding="ascii")
            report["population"] = trace.verify_capture_coverage(sidecar, selection, summary)
        if self.change_capture is not None:
            self.change_capture(report, query_start)
        return report

    def replay(self, executable, path, options):
        codes, nodes = self.recorded[path]
        lines, counts = [], [0] * len(replay.CANDIDATE_OUTCOMES)
        for index, code in enumerate(codes, 1):
            verdict = (0, 1, 3)[code] if code < 3 else 2
            counts[verdict] += 1
            lines.append(f"Q {index} {code} {verdict}\n")
        lines.append("DONE " + " ".join(map(str, (nodes, len(codes), *counts))) + "\n")
        with patch.object(replay, "run_replay", return_value=("".join(lines), 1)):
            report = replay.replay_trace(executable, path, options)
        if self.after_replay is not None:
            self.after_replay(path)
        return report

    def corpus(self, name="output", *, roots=None, args=()):
        directory = self.work / name
        command = ["--tools", str(self.work), "--out", str(directory), *args]
        for root in roots or (self.root,):
            command.extend(("--root", root))
        with redirect_stdout(StringIO()):
            status = corpus.main(command)
        return status, json.loads((directory / "corpus.json").read_text(encoding="utf-8")), directory

    def assert_failed_root(self, report, reason):
        self.assertEqual(report["status"], "failed")
        self.assertEqual(report["roots"][0]["status"], "failed")
        self.assertIn(reason, report["roots"][0]["error"])
        self.assertEqual(report["verified_totals"]["roots"], 0)
        self.assertEqual(report["verified_totals"]["queries"], 0)

    def test_windows_cover_the_full_population_in_order(self):
        status, report, directory = self.corpus(args=("--window-size", "3", "--max-windows", "3"))
        self.assertEqual(status, 0)
        self.assertEqual(report["kind"], "ouro.conversion-corpus.v2")
        self.assertEqual(self.selections, [(1, 1, 3), (4, 1, 3), (7, 1, 3)])
        row = report["roots"][0]
        self.assertEqual(row["coverage_kind"], "census")
        self.assertEqual(row["queries"], row["population_queries"])
        self.assertEqual(row["population"]["digest"], oracle_digest(CODES))
        self.assertEqual(row["population"]["declarations"], 5)
        self.assertEqual(row["population"]["outcomes"]["NormalizeStringType"], 1)
        self.assertEqual(row["candidate"], {"equal": 2, "unequal": 2, "unsupported": 2, "exhausted": 1})
        for index, part in enumerate(row["parts"], 1):
            self.assertEqual(part["directory"], f"window-{index:03d}")
            part_path = directory / row["directory"] / part["directory"]
            saved = json.loads((part_path / "replay.json").read_text(encoding="utf-8"))
            self.assertEqual(part["coverage"], saved["coverage"])
            self.assertTrue((part_path / "baseline.stdout").is_file())
            self.assertTrue((part_path / "instrumented.stdout").is_file())
            self.assertEqual(part["trace_sha256"], sha256_file(part_path / "trace.jsonl"))
        self.assertEqual([part["coverage"]["queries"] for part in row["parts"]], [3, 3, 1])

    def test_legacy_default_preserves_flat_totals_and_hashes(self):
        self.evidence.pop("capture_coverage")
        status, report, _ = self.corpus()
        self.assertEqual(status, 0)
        self.assertEqual(report["kind"], "ouro.conversion-corpus.v1")
        self.assertEqual(self.selections, [(1, 1, 0)])
        row = report["roots"][0]
        self.assertEqual(row["queries"], len(CODES))
        self.assertIsNone(row["population"])
        part, = row["parts"]
        self.assertEqual(part["directory"], ".")
        self.assertEqual(row["trace_sha256"], part["trace_sha256"])
        self.assertEqual(row["wire_sha256"], part["wire_sha256"])

    def test_selected_corpus_requires_population_evidence(self):
        self.evidence.pop("capture_coverage")
        status, report, _ = self.corpus(args=("--query-stride", "3"))
        self.assertEqual(status, 1)
        self.assert_failed_root(report, "capture population evidence is missing")

    def test_sample_keeps_its_label_and_full_denominator(self):
        status, report, _ = self.corpus(args=("--query-stride", "3"))
        self.assertEqual(status, 0)
        self.assertEqual(report["kind"], "ouro.conversion-corpus.v2")
        self.assertEqual(self.selections, [(1, 3, 0)])
        row = report["roots"][0]
        self.assertEqual((row["coverage_kind"], row["queries"], row["population_queries"]), ("sample", 3, len(CODES)))
        self.assertEqual(row["parts"][0]["outcome_digest"], oracle_digest(CODES[::3]))
        self.assertEqual(report["verified_totals"]["coverage_kind"], "sample")
        self.assertEqual(report["verified_totals"]["population_queries"], len(CODES))

    def test_window_budget_stops_after_discovery(self):
        status, report, _ = self.corpus(args=("--window-size", "3", "--max-windows", "2"))
        self.assertEqual(status, 1)
        self.assert_failed_root(report, "7 queries need 3 windows; --max-windows is 2")
        self.assertEqual(self.selections, [(1, 1, 3)])

    def test_windows_reject_changed_source_output_population_and_positions(self):
        for field, value, reason in (
            (("source_closure", "sha256"), "0" * 64, "source closure changed"),
            (("runs", "baseline", "stdout", "sha256"), "0" * 64, "checker output changed"),
            (("population", "queries"), len(CODES) + 1, "query population changed"),
            (("population", "declarations"), 6, "query population changed"),
            (("population", "outcomes"), [0], "query population changed"),
            (("population", "digest"), "0" * 16, "query population changed"),
            (("population", "start"), 5, "window gap or excess at query 4"),
        ):
            def change(report, start, field=field, value=value):
                if start == 4:
                    for key in field[:-1]:
                        report = report[key]
                    report[field[-1]] = value

            self.change_capture = change
            with self.subTest(field=field):
                status, report, _ = self.corpus("-".join(field), args=("--window-size", "3"))
                self.assertEqual(status, 1)
                self.assert_failed_root(report, reason)

    def test_window_stitching_rejects_reordered_population_with_same_histogram(self):
        self.full_codes = tuple(reversed(CODES))
        status, report, _ = self.corpus(args=("--window-size", "3"))
        self.assertEqual(status, 1)
        self.assert_failed_root(report, "joined window oracle digest differs")

    def test_archive_has_deterministic_order_hash_and_bytes(self):
        roots = (self.root, "compiler/core.ouro")
        status, first, directory = self.corpus("first", roots=roots)
        other_status, second, _ = self.corpus("second", roots=roots[::-1])
        self.assertEqual((status, other_status), (0, 0))
        self.assertEqual(first["order"], sorted(roots))
        self.assertEqual(first["order"], second["order"])
        self.assertEqual(first["sources"], second["sources"])
        path = directory / first["sources"]["path"]
        self.assertEqual(first["sources"]["sha256"], sha256_file(path))
        with ZipFile(path) as archive:
            self.assertEqual(archive.namelist(), sorted(self.sources))
            self.assertEqual({name: archive.read(name) for name in archive.namelist()}, self.sources)

    def test_source_mutation_before_archive_fails_corpus(self):
        self.after_replay = lambda _path: (self.repo / "values.ouro").write_bytes(b"-- Shaped bytes\r\n")
        status, report, _ = self.corpus()
        self.assertEqual(status, 1)
        self.assertEqual(report["status"], "failed")
        self.assertIn("source changed before archiving (values.ouro)", report["error"])
        self.assertNotIn("sources", report)


if __name__ == "__main__":
    unittest.main()
