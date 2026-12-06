#!/usr/bin/env python3
"""Check capture coverage with the built conversion trace executables."""
from __future__ import annotations

import argparse
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import conversion_trace as trace
from conversion_trace_e2e import ENGINE_ENV, STATS_ENV, engine_stats
from redundant_work_support import run_bounded


def query_contents(path: Path, root: str, shared_nodes: dict) -> list:
    # Wire IDs are local to a trace. Use the same structural IDs for both traces.
    references = [0]
    queries = []
    for row in trace.iter_trace(path, expected_root=root):
        if row[0] == "node":
            _, _, tag, size, payload = row
            if tag >= 0 or tag == trace.CAT:
                payload = tuple(references[child] for child in payload)
            elif isinstance(payload, list):
                payload = tuple(payload)
            node = (tag, size, payload)
            references.append(shared_nodes.setdefault(node, len(shared_nodes) + 1))
        elif row[0] == "query":
            _, _, owner, *values = row
            if owner is not None:
                ordinal, mode, item = owner
                owner = (ordinal, references[mode], references[item])
            queries.append((owner, tuple(references[ref] for ref in values)))
    return queries


class NativeCaptureTests(unittest.TestCase):
    baseline: Path
    instrumented: Path
    source = "core suite 雪.ouro"
    refused = "ранний отказ.ouro"

    def setUp(self):
        temporary = TemporaryDirectory(prefix="ouro-conversion-native-")
        self.addCleanup(temporary.cleanup)
        self.work = Path(temporary.name).resolve() / "снег 雪"
        self.work.mkdir()
        source_bytes = (trace.ROOT / "samples/bench/core_suite.ouro").read_bytes()
        (self.work / self.source).write_bytes(source_bytes)
        (self.work / self.refused).write_bytes(b"def broken : := ;\n")

    def run_checker(self, image: Path, root: str, env: dict[str, str] | None = None) -> dict:
        result = run_bounded([str(image), "--snapshot", root, root], self.work,
                             timeout_seconds=20, memory_mib=512, env=env, capture_bytes=True)
        self.assertTrue(result["memory_enforced"] and result["descendants_enforced"], result)
        self.assertFalse(result["output_truncated"], result)
        return result

    def output_environment(self, label: str, root: str) -> dict[str, str]:
        return {
            trace.TRACE_ENV: str(self.work / f"{label} трасса.jsonl"),
            trace.TRACE_ROOT_ENV: root,
            trace.COVERAGE_ENV: str(self.work / f"{label} покрытие.json"),
        }

    def capture(self, label: str, root: str, expected: dict, selection: tuple[int, int, int] | None = None):
        env = self.output_environment(label, root)
        if selection is not None:
            env.update(zip(trace.QUERY_ENV, map(str, selection)))
        self.assertEqual(self.run_checker(self.instrumented, root, env), expected)
        path = Path(env[trace.TRACE_ENV])
        summary = trace.analyze_trace(path, expected_root=root)
        stats = trace.verify_capture_coverage(Path(env[trace.COVERAGE_ENV]),
                                              selection or trace.DEFAULT_SELECTION, summary)
        return path, summary, stats

    def test_selected_queries_equal_the_same_queries_in_the_full_trace(self):
        baseline = self.run_checker(self.baseline, self.source)
        self.assertEqual((baseline["status"], baseline["returncode"], baseline["stdout"].splitlines(),
                          baseline["stderr"]), ("ok", 0, [b"CHECK_OK"], b""))
        full_path, full_summary, full = self.capture("full", self.source, baseline)
        self.assertEqual(full["queries"], full["recorded"])
        self.assertEqual(full["digest"], full["recorded_digest"])
        self.assertEqual(full["outcomes"], full["recorded_outcomes"])
        self.assertGreater(full["declarations"], full_summary["declaration_coverage"]["observed_invocations"])

        legacy = self.output_environment("legacy", self.source)
        del legacy[trace.COVERAGE_ENV]
        self.assertEqual(self.run_checker(self.instrumented, self.source, legacy), baseline)
        self.assertEqual(Path(legacy[trace.TRACE_ENV]).read_bytes(), full_path.read_bytes())

        shared_nodes = {}
        full_queries = query_contents(full_path, self.source, shared_nodes)
        start, stride, limit = 2, 3, 5
        expected = full_queries[start - 1::stride][:limit]
        self.assertEqual(len(expected), limit)
        self.assertGreater(len({owner for owner, _ in expected if owner is not None}), 1)
        for label, selection, queries in (
            ("sample", (start, stride, limit), expected),
            ("empty", (trace.MAX_ORDINAL, trace.MAX_ORDINAL, 0), []),
        ):
            with self.subTest(selection=selection):
                path, summary, stats = self.capture(label, self.source, baseline, selection)
                for field in ("queries", "declarations", "outcomes", "digest"):
                    self.assertEqual(stats[field], full[field], field)
                self.assertEqual(query_contents(path, self.source, shared_nodes), queries)
                self.assertEqual(stats["recorded"], len(queries))
                if not queries:
                    self.assertEqual(summary["node_count"], 0)
                    self.assertEqual(stats["recorded_digest"], f"{trace.FNV_OFFSET:016x}")

    def test_early_refusal_writes_complete_zero_coverage(self):
        baseline = self.run_checker(self.baseline, self.refused)
        self.assertEqual((baseline["status"], baseline["returncode"], baseline["stdout"]), ("failed", 1, b""))
        self.assertIn(b"compiler rejected", baseline["stderr"])
        path, summary, stats = self.capture("refusal", self.refused, baseline)
        self.assertEqual(list(trace.iter_trace(path, expected_root=self.refused)),
                         [[trace.TRACE_KIND, 1, self.refused.encode().hex()], ["complete", 0, 0]])
        self.assertEqual((summary["query_count"], stats["queries"], stats["recorded"], stats["declarations"]),
                         (0, 0, 0, 0))
        self.assertEqual(stats["digest"], f"{trace.FNV_OFFSET:016x}")

        stats_path = self.work / "движок 雪.json"
        result = self.run_checker(self.instrumented, self.refused, {ENGINE_ENV: "reference", STATS_ENV: str(stats_path)})
        self.assertEqual(result, baseline)
        self.assertEqual(engine_stats(stats_path, "reference", clocked=False)["queries"], 0)

    def assert_observer_failure(self, env: dict[str, str], diagnostic: str):
        result = self.run_checker(self.instrumented, self.refused, env)
        self.assertEqual((result["status"], result["returncode"], result["stdout"]), ("failed", 125, b""), result)
        self.assertIn(diagnostic.encode(), result["stderr"])

    def test_selection_environment_is_strict(self):
        start, stride, limit = trace.QUERY_ENV
        env = self.output_environment("invalid", self.refused)
        for name, value in ((start, ""), (start, "0"), (start, "+1"), (start, "１"), (stride, "0"),
                            (stride, " 1"), (limit, "1 "), (limit, "-1"), (limit, str(trace.MAX_ORDINAL + 1))):
            with self.subTest(name=name, value=value):
                self.assert_observer_failure({**env, name: value}, name)
                self.assertFalse(Path(env[trace.TRACE_ENV]).exists())
                self.assertFalse(Path(env[trace.COVERAGE_ENV]).exists())
        missing_stats = {**env, start: "1"}
        del missing_stats[trace.COVERAGE_ENV]
        self.assert_observer_failure(missing_stats, f"query selection requires {trace.COVERAGE_ENV}")
        missing_trace = dict(env)
        del missing_trace[trace.TRACE_ENV]
        self.assert_observer_failure(missing_trace, f"capture coverage requires {trace.TRACE_ENV}")

    def test_trace_and_coverage_files_are_exclusive(self):
        for label, key, diagnostic in (
            ("trace", trace.TRACE_ENV, "could not create trace file exclusively"),
            ("coverage", trace.COVERAGE_ENV, "could not create coverage file exclusively"),
        ):
            with self.subTest(artifact=label):
                env = self.output_environment(label, self.refused)
                path = Path(env[key])
                original = b"existing evidence\n"
                path.write_bytes(original)
                self.assert_observer_failure(env, diagnostic)
                self.assertEqual(path.read_bytes(), original)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tools", type=Path, required=True, help="directory with built baseline and instrumented tools")
    parser.add_argument("-v", "--verbose", action="store_true")
    options = parser.parse_args(argv)
    tools = options.tools.resolve()
    suffix = ".exe" if os.name == "nt" else ""
    NativeCaptureTests.baseline = tools / f"baseline{suffix}"
    NativeCaptureTests.instrumented = tools / f"instrumented{suffix}"
    for binary in (NativeCaptureTests.baseline, NativeCaptureTests.instrumented):
        if not binary.is_file():
            parser.error(f"missing built tool: {binary}")
    suite = unittest.defaultTestLoader.loadTestsFromTestCase(NativeCaptureTests)
    return 0 if unittest.TextTestRunner(verbosity=2 if options.verbose else 1).run(suite).wasSuccessful() else 1


if __name__ == "__main__":
    raise SystemExit(main())
