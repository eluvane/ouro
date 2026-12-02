"""Regression cases for production lint subshard observations and proposals."""
from __future__ import annotations

from collections import Counter
from contextlib import redirect_stdout
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

import ci_gate
from lint_shard_timing import compare_lint_shards, main
from local_scheduler import Allocation
from repo_support import sha256_bytes


def production_summary():
    gates = []
    for parent, seconds in enumerate(((11, 10), (1, 1), (6, 2), (4, 1)), 1):
        name = f"lint-production-{parent}"
        command = ["sh", "scripts/lint_suite.sh", "--phase=production", f"--shard={parent}/4"]
        base = {"name": name, "workspace": f"scratch/{name}", "command": command,
                "blocking": True, "status": "pass", "returncode": 0}
        workers = [{**base, "name": f"{name}-worker-{part}", "lint_subshard": f"{part}/2",
                    "started_s": 15, "finished_s": 15 + elapsed, "jobs": 1, "memory_mib": 3072,
                    "sampled_peak_rss_mib": 100.0} for part, elapsed in enumerate(seconds, 1)]
        gates.append({**base, "lint_workers": workers, "lint_workers_not_run": []})
    return {"kind": ci_gate.REPORT_KIND, "profile": "manual", "group": "lint-production",
            "pass": True, "not_run": [], "blocking_failures": [], "gates": gates}


class LintShardTimingTests(unittest.TestCase):
    def test_cli_identifies_the_source_summary_of_the_proposal(self):
        data = json.dumps(production_summary(), indent=2).encode()
        with tempfile.TemporaryDirectory() as temp:
            summary = Path(temp) / "ci-summary.json"
            summary.write_bytes(data)
            output = io.StringIO()
            with patch.object(sys, "argv", ["lint_shard_timing.py", str(summary)]), redirect_stdout(output):
                self.assertEqual(main(), 0)
        result = json.loads(output.getvalue())
        self.assertEqual(result["summary_sha256"], sha256_bytes(data))
        self.assertEqual(len(result["proposed"]["groups"]), 4)

    def test_collects_memory_at_execution_and_keeps_the_native_worker_selector(self):
        stages = [("lint-production-2", (), 2.5, None),
                  ("lint-production-2-worker-1", ((ci_gate.LINT_STAGE_ENV, "worker"),
                                                  (ci_gate.LINT_SUBSHARD_ENV, "1/2")), 2.5, "1/2"),
                  ("lint-production-2-setup", ((ci_gate.LINT_STAGE_ENV, "setup"),), None, None)]
        for name, env, peak, selector in stages:
            gate = ci_gate.Gate(name, [sys.executable, "-V"], ("manual",), env=env)
            with (self.subTest(name=name), tempfile.TemporaryDirectory() as temp,
                  patch("ci_gate.subprocess.Popen") as spawn, patch("ci_gate.time.sleep"),
                  patch("memory_watch.tree_rss_kb", return_value=2560) as sample, redirect_stdout(io.StringIO())):
                spawn.return_value.poll.side_effect = (None, 0)
                spawn.return_value.pid = 77
                spawn.return_value.returncode = 0
                row = ci_gate.run_gate(gate, out=Path(temp), workspace=Path(temp), allocation=Allocation(1, 3072))
                if peak is None:
                    sample.assert_not_called()
                else:
                    sample.assert_called_once_with(77)
                self.assertEqual((row.get("lint_subshard"), row.get("sampled_peak_rss_mib"), row["returncode"]),
                                 (selector, peak, 0))

    def test_four_groups_retain_every_native_selection_and_source_exactly_once(self):
        result = compare_lint_shards(production_summary())
        self.assertEqual(result["worker_count"], 8)
        self.assertEqual(result["registered"]["max_group_worker_us"], 21_000_000)
        self.assertEqual(result["proposed"]["max_group_worker_us"], 12_000_000)
        self.assertEqual(result["proposed"]["sum_group_peak_rss_mib"], 400)
        groups = result["proposed"]["groups"]
        self.assertEqual([row["gate"] for row in groups], [f"lint-production-{i}" for i in range(1, 5)])
        selectors = [selection for group in groups for selection in group["native_selections"]]
        self.assertEqual(Counter((row["shard"], row["subshard"]) for row in selectors),
                         Counter((f"{parent}/4", f"{part}/2") for parent in range(1, 5) for part in (1, 2)))
        for count in (1, 7, 8, 67):
            with self.subTest(count=count):
                files = list(range(count))
                selected = []
                for row in selectors:
                    parent, parents = map(int, row["shard"].split("/"))
                    part, parts = map(int, row["subshard"].split("/"))
                    selected.extend(files[parent - 1::parents][part - 1::parts])
                self.assertCountEqual(selected, files)

    def test_keeps_the_registered_groups_when_the_sum_of_group_peaks_would_rise(self):
        summary = production_summary()
        for worker in summary["gates"][0]["lint_workers"]:
            worker["sampled_peak_rss_mib"] = 2000
        result = compare_lint_shards(summary)
        self.assertEqual(result["registered"]["sum_group_peak_rss_mib"], 2300)
        self.assertEqual(result["proposed"], result["registered"])

    def test_four_whole_shards_do_not_supply_individual_worker_weights(self):
        summary = production_summary()
        for gate in summary["gates"]:
            gate["elapsed_s"] = 100
            del gate["lint_workers"]
        with self.assertRaisesRegex(ValueError, "native lint worker partition"):
            compare_lint_shards(summary)

    def test_rejects_a_complete_gate_from_a_different_checkout(self):
        summary = production_summary()
        gate = summary["gates"][1]
        for row in [gate, *gate["lint_workers"]]:
            row["workspace"] = f"other-run/{gate['name']}"
        with self.assertRaisesRegex(ValueError, "different frozen CI checkout"):
            compare_lint_shards(summary)

    def test_rejects_duplicate_missing_and_additional_gates_or_workers(self):
        report = production_summary()
        first, *rest = report["gates"]
        workers = first["lint_workers"]
        cases = ([first, first, *rest[1:]], [first, *rest[:-1]], [first, *rest, {**first, "name": "lint-production-5"}],
                 [{**first, "lint_workers": workers[:1]}, *rest], [{**first, "lint_workers": [workers[0]] * 2}, *rest],
                 [{**first, "lint_workers_not_run": [workers[0]["name"]]}, *rest])
        for gates in cases:
            with self.subTest(gates=gates), self.assertRaises(ValueError):
                compare_lint_shards({**report, "gates": gates})

    def test_rejects_incompatible_worker_measurements_and_verdicts(self):
        invalid = (("lint_subshard", "2/2"), ("returncode", 1), ("workspace", "other-checkout"),
                   ("command", ["sh", "scripts/lint_suite.sh", "--phase=production", "--shard=2/4"]),
                   ("jobs", 2), ("memory_mib", 6144), ("sampled_peak_rss_mib", None),
                   ("sampled_peak_rss_mib", 3073), ("finished_s", float("nan")), ("finished_s", 15))
        for key, value in invalid:
            with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                report = production_summary()
                report["gates"][0]["lint_workers"][0][key] = value
                compare_lint_shards(report)


if __name__ == "__main__":
    unittest.main()
