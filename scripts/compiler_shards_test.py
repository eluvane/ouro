"""Check the compiler shard scheduling and result protocol."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import contextlib
from dataclasses import replace
import io
import json
import os
from pathlib import Path
from stat import FILE_ATTRIBUTE_REPARSE_POINT, S_IFDIR
import subprocess
import sys
import tempfile
from threading import Barrier, Event, Lock
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import ci_results
import compiler_shards
import native_tool_build
from compiler_shards import (
    COMPILER_SHARDS, SHARD_MEMORY_MIB, SHARD_PREWARM_ENV, SHARD_PREWARM_TIMEOUT_S,
    SUITE_CACHE_MISS_ENV,
)
from local_scheduler import CheckoutSnapshot, JOBS_ENV, MEMORY_ENV
from local_scheduler_test import scheduler_host
from native_tool_build import COMPILER_SHARD_C_WORKERS_ENV
from repo_support import hash_json


def heap_trace(rows):
    return "".join(f"OURO_MEM_HEAP label={label} live_bytes=0 total_alloc_bytes={value} reclaimed_bytes=0\n"
                   for label, value in rows).encode()


class CompilerShardTests(unittest.TestCase):
    def test_preprocessing_profile_measures_repeated_visits_on_the_same_source_bytes(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            compiler = root / "compiler"
            compiler.write_bytes(b"fixture")
            (root / "leaf.ouro").write_bytes(b"original source")
            (root / "one.ouro").write_bytes(b'import "leaf.ouro";')
            (root / "two.ouro").write_bytes(b'import "one.ouro";')
            postorders = {"one.ouro": ["leaf.ouro", "one.ouro"],
                          "two.ouro": ["leaf.ouro", "one.ouro", "two.ouro"], "leaf.ouro": ["leaf.ouro"]}
            totals = {"one.ouro": [40, 48], "two.ouro": [80, 90, 102], "leaf.ouro": [50]}

            def check(command, *, cwd, env, **limits):
                entry = command[2]
                units = postorders[entry]
                self.assertEqual(command, [str(compiler), "check", entry, "999999",
                                           *(arg for path in units for arg in ("--unit", path))])
                self.assertEqual(env["OURO_MEM_TRACE"], "1")
                self.assertEqual(limits, {"timeout_s": SHARD_PREWARM_TIMEOUT_S, "memory_mb": SHARD_MEMORY_MIB})
                self.assertEqual((cwd / "leaf.ouro").read_bytes(), b"original source")
                (root / "leaf.ouro").write_bytes(b"modified source")
                trace = [("before-unit-list", 5), *(("frontend-after-preprocess-unit", value) for value in totals[entry]),
                         ("frontend-after-preprocess", totals[entry][-1]), ("frontend-after-parse-unit", 1000)]
                return SimpleNamespace(status="ok", returncode=0, stdout=b"CHECK_OK\n", stderr=heap_trace(trace), elapsed_s=1)

            with patch("ourosmith.limits.run_limited_bytes", side_effect=check):
                report = compiler_shards.profile_preprocessing(root, compiler, list(postorders))
            self.assertEqual((report["unit_visits"], report["distinct_units"], report["repeat_visits"],
                              report["measured_repeat_visits"], report["repeat_allocated_bytes"]), (6, 3, 3, 2, 22))
            self.assertEqual([(row["unit"], row["visits"], row["measured_repeat_visits"], row["repeat_allocated_bytes"])
                              for row in report["repeated_units"]], [("leaf.ouro", 3, 1, 12), ("one.ouro", 2, 1, 10)])
            self.assertEqual([(row["setup_and_root_allocated_bytes"], row["imports_allocated_bytes"])
                              for row in report["fixtures"]], [(35, 8), (75, 22), (45, 0)])
            for change, error in (("source", "frozen preprocessing source"), ("compiler", "compiler changed")):
                def change_after_check(command, *, cwd, change=change, **options):
                    result = check(command, cwd=cwd, **options)
                    target = cwd / "leaf.ouro" if change == "source" else compiler
                    target.write_bytes(b"changed")
                    return result

                (root / "leaf.ouro").write_bytes(b"original source")
                with (self.subTest(change=change), patch("ourosmith.limits.run_limited_bytes", side_effect=change_after_check),
                      self.assertRaisesRegex(ValueError, error)):
                    compiler_shards.profile_preprocessing(root, compiler, ["one.ouro"])
            for result in (SimpleNamespace(status="ok", returncode=1, stdout=b"CHECK_OK\n", stderr=b"failure"),
                           SimpleNamespace(status="ok", returncode=0, stdout=b"", stderr=b"")):
                with (patch("ourosmith.limits.run_limited_bytes", return_value=result),
                      self.assertRaisesRegex(ValueError, "one.ouro: compiler check")):
                    compiler_shards.profile_preprocessing(root, compiler, ["one.ouro"])

    def test_preprocessing_trace_rejects_missing_reordered_and_decreasing_counters(self):
        before, unit, after = "before-unit-list", "frontend-after-preprocess-unit", "frontend-after-preprocess"
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            compiler = root / "compiler"
            compiler.write_bytes(b"fixture")
            (root / "test.ouro").write_bytes(b"fixture")
            for rows in ([], [(before, 0), (after, 5)], [(unit, 0), (before, 4), (after, 5)],
                         [(before, 8), (unit, 4), (after, 5)], [(before, "unknown"), (unit, 4), (after, 5)],
                         [(before, 0), ("frontend-after-parse-unit", 3), (unit, 4), (after, 5)]):
                result = SimpleNamespace(status="ok", returncode=0, stdout=b"CHECK_OK\n", stderr=heap_trace(rows))
                with (self.subTest(rows=rows), patch("ourosmith.limits.run_limited_bytes", return_value=result),
                      self.assertRaisesRegex(ValueError, "test.ouro")):
                    compiler_shards.profile_preprocessing(root, compiler, ["test.ouro"])

    def test_cost_balance_requires_one_complete_run_and_preserves_native_assignment(self):
        from ci_gate import compiler_fixture_rows

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            tests = root / "tests"
            tests.mkdir()
            catalog = root / "tools/test/suites.ouro"
            catalog.parent.mkdir(parents=True)
            names = [*(f"case_{i:02}" for i in range(31)), "source_spans"]
            rows = [(name, f"tests/{name}.ouro") for name in names[:-1]]
            rows.append(("source_spans", "tests/source_span_tests.ouro"))
            for _, entry in rows:
                (root / entry).write_text("", encoding="utf-8")
            literals = [f'MkSuiteFixture "{name}" "{path}" Z SuiteGolden'
                        + ("Required" if name == "case_03" else "None") for name, path in rows]
            catalog.write_text("def compiler_check_suite_fixtures : List SuiteFixture :=\n["
                               + ",\n".join(literals) + "];\n", encoding="utf-8")
            original = compiler_shards.fixture_plan(root)
            original_bytes = catalog.read_bytes()
            digest = hash_json(rows)
            heavy = set(original["compiler-checking-1"])
            reports = []
            for gate, entries in original.items():
                report = {
                    "kind": compiler_shards.FIXTURE_REPORT_KIND, "gate": gate, "status": "pass", "returncode": 0,
                    "inventory_sha256": digest, "fixture_ids": entries, "completed_fixture_ids": entries,
                    "revision": "a" * 40, "plan_digest": "b" * 64, "run_id": "17", "run_attempt": "1",
                    "fixture_costs": [{"fixture": entry, "prepare_ns": 10, "run_ns": 600 if entry in heavy else 1}
                                      for entry in entries],
                }
                path = root / (gate + ".json")
                path.write_text(json.dumps(report), encoding="utf-8")
                reports.append(path)
            first = reports[0]
            first_report = json.loads(first.read_bytes())
            balance = compiler_shards.rebalance_from_reports
            local = root / "shards.json"
            local_rows = []
            by_path = {path: name for name, path in rows}
            for path in reports:
                hosted = json.loads(path.read_bytes())
                lines = [f"COMPILER_CHECK_OK {by_path[entry]}-run" for entry in hosted["fixture_ids"]]
                local_rows.append({"shard": int(hosted["gate"].rsplit("-", 1)[1]), "pass": True,
                                   "returncode": 0, "elapsed_s": 1, "fixture_costs": hosted["fixture_costs"],
                                   "fixture_rows": lines, "completed_rows": lines})
            local.write_text(json.dumps({"kind": compiler_shards.SHARD_REPORT_KIND, "inventory_sha256": digest,
                                         "checkout_key": "7" * 64, "native": False, "pass": True, "shards": local_rows}),
                             encoding="utf-8")
            with patch("ci_results.checked_commit") as revision:
                candidate = balance(root, reports, update_inventory=False)
                self.assertEqual(candidate, balance(root, list(reversed(reports)), update_inventory=False))
                with (patch.object(compiler_shards, "ROOT", root),
                      patch.object(sys, "argv", ["compiler_shards.py", "--compare-shards", *map(str, reports)]),
                      contextlib.redirect_stdout(io.StringIO()) as output):
                    self.assertEqual(compiler_shards.main(), 0)
                    modeled = json.loads(output.getvalue())
                registered = modeled["registered"]
                self.assertEqual([group["fixture_ids"] for group in registered["shards"]], list(original.values()))
                self.assertEqual([item["shard_count"] for item in modeled["balanced"]], [8, 12, 16])
                self.assertEqual([group["fixture_ids"] for group in modeled["balanced"][-1]["shards"]],
                                 list(candidate.values()))
                self.assertEqual(modeled["fixture_count"], len(rows))
                self.assertEqual(modeled["total_fixture_work_ns"], len(heavy) * 610 + (len(rows) - len(heavy)) * 11)
                for item in [registered, *modeled["balanced"]]:
                    groups = item["shards"]
                    self.assertEqual(len(groups), item["shard_count"])
                    self.assertEqual(groups[-1]["fixture_ids"], ["tests/source_span_tests.ouro"])
                    self.assertCountEqual([entry for group in groups for entry in group["fixture_ids"]], list(by_path))
                    work = [sum(610 if path in heavy else 11 for path in group["fixture_ids"]) for group in groups]
                    self.assertEqual([group["fixture_work_ns"] for group in groups], work)
                    self.assertEqual(max(work), item["max_shard_fixture_work_ns"])
                    self.assertEqual(sum(work), modeled["total_fixture_work_ns"])
                with self.assertRaisesRegex(ValueError, "missing compiler shard"):
                    compiler_shards.compare_shard_counts(root, reports[:-1])
                with (patch.object(sys, "argv", ["compiler_shards.py", "--compare-shards", str(local),
                                                "--update-inventory"]), contextlib.redirect_stderr(io.StringIO()),
                      self.assertRaises(SystemExit) as denied):
                    compiler_shards.main()
                self.assertEqual(denied.exception.code, 2)
                with patch.object(compiler_shards, "CheckoutSnapshot") as snapshot:
                    snapshot.return_value.content_key.return_value = "7" * 64
                    self.assertEqual(candidate, balance(root, [local], update_inventory=False))
                    self.assertEqual(modeled, compiler_shards.compare_shard_counts(root, [local]))
                    snapshot.return_value.content_key.return_value = "8" * 64
                    with self.assertRaisesRegex(ValueError, "stale"):
                        balance(root, [local], update_inventory=True)
                self.assertEqual(catalog.read_bytes(), original_bytes)
                self.assertTrue(all(len(set(entries) & heavy) <= 1 for entries in candidate.values()))
                self.assertEqual(candidate["compiler-checking-16"], original["compiler-checking-16"])
                self.assertEqual(list(map(len, candidate.values())), list(map(len, original.values())))
                self.assertCountEqual([entry for entries in candidate.values() for entry in entries],
                                      [entry for _, entry in rows])
                with self.assertRaisesRegex(ValueError, "missing compiler shard"):
                    balance(root, reports[1:], update_inventory=True)
                with self.assertRaisesRegex(ValueError, "duplicate"):
                    balance(root, [*reports, first], update_inventory=True)
                sample, *rest = first_report["fixture_costs"]
                phases = {**sample, "prewarm_ns": 2, "check_ns": 3, "build_ns": 5}
                first.write_text(json.dumps({**first_report, "fixture_costs": [phases, *rest]}), encoding="utf-8")
                self.assertEqual(candidate, balance(root, reports, update_inventory=False))
                for wrong in ({"build_ns": 6}, {"prewarm_ns": None}, {"check_ns": False}):
                    first.write_text(json.dumps({**first_report, "fixture_costs": [{**phases, **wrong}, *rest]}), encoding="utf-8")
                    with self.assertRaisesRegex(ValueError, "preparation phases"):
                        balance(root, reports, update_inventory=False)
                for change in ({"run_attempt": "2"}, {"revision": "c" * 40}, {"plan_digest": "d" * 64},
                               {"inventory_sha256": "e" * 64}, {"returncode": False}, {"returncode": 1},
                               {"status": "failed"}, {"completed_fixture_ids": []}, {"fixture_costs": []},
                               {"fixture_costs": [first_report["fixture_costs"][0]] * len(first_report["fixture_ids"])}):
                    with self.subTest(change=change):
                        first.write_text(json.dumps({**first_report, **change}), encoding="utf-8")
                        with self.assertRaises(ValueError):
                            balance(root, reports, update_inventory=True)
                        self.assertEqual(catalog.read_bytes(), original_bytes)
                first.write_text(json.dumps(first_report), encoding="utf-8")
                self.assertEqual(candidate, balance(root, reports, update_inventory=True))
                revision.assert_called_with(root, "a" * 40)
            self.assertEqual(candidate, compiler_shards.fixture_plan(root))
            self.assertCountEqual(compiler_fixture_rows(root), rows)
            updated = catalog.read_text(encoding="utf-8")
            self.assertTrue(all(literal in updated for literal in literals))

    def test_collect_exact_linux_cohort_and_report_p95_and_memory(self):
        from ci_gate import compiler_fixture_rows
        from ci_results import REPORT_KIND

        root = compiler_shards.ROOT
        rows = compiler_fixture_rows(root)
        plan = compiler_shards.fixture_plan(root)
        digest = hash_json(rows)
        with tempfile.TemporaryDirectory() as temporary, patch("ci_results.checked_commit"), patch.dict(os.environ, {}, clear=True):
            directory = Path(temporary) / "receipts"
            directory.mkdir()
            profile = directory.parent / "profile.json"
            self.assertIn("0/16", compiler_shards.collect_results(root, directory, profile))
            self.assertFalse(profile.exists())
            phases = {"prewarm_ns": 0, "check_ns": 6 * 10**9, "build_ns": 2 * 10**9}
            for index, (gate, entries) in enumerate(plan.items(), 1):
                owner = f"linux-compiler-{index}"
                receipt_dir = directory / ("full-result-1-" + owner)
                receipt_dir.mkdir()
                costs = [{"fixture": fixture, "prepare_ns": (8 if index in (1, 2, 3) else 1) * 10**9,
                          "run_ns": 10**9, "sampled_peak_rss_kib": (2500 if index == 1 and slot < 2 else 100) * 1024}
                         for slot, fixture in enumerate(entries)]
                if index == 1:
                    costs[0].update(phases)
                shard = {"kind": compiler_shards.FIXTURE_REPORT_KIND, "gate": gate, "status": "pass", "returncode": 0,
                         "run_id": "10", "run_attempt": "1", "revision": "a" * 40, "plan_digest": "b" * 64,
                         "inventory_sha256": digest, "fixture_ids": entries, "completed_fixture_ids": entries, "fixture_costs": costs}
                receipt = {"kind": REPORT_KIND, "job_id": owner, "pass": True, "not_run": [], "blocking_failures": [],
                           "tested_sha": shard["revision"], "plan_digest": shard["plan_digest"],
                           "build_identity": {"run_id": "10", "run_attempt": "1", "compiler_sha256": "c" * 64},
                           "gates": [{"name": gate, "blocking": True, "returncode": 0, "status": "pass",
                                      "fixture_ids": entries, "compiler_shard_profile": shard}]}
                first = receipt_dir / "ci-summary.json"
                first.write_text(json.dumps(receipt), encoding="utf-8")
            (directory / "full-result-1-windows-compiler-1").mkdir()
            self.assertIn("Modeled p95", compiler_shards.collect_results(root, directory, profile))
            result = json.loads(profile.read_bytes())
            samples = result["reports"][0]["fixture_costs"]
            self.assertEqual({key: samples[0].get(key) for key in phases}, phases)
            self.assertTrue(phases.keys().isdisjoint(samples[1]))
            model = compiler_shards.compare_shard_counts(root, [profile])
            self.assertEqual(model, result["model"])
            before, after = model["registered"], model["balanced"][-1]
            self.assertEqual(model["measured_rss_fixtures"], len(rows))
            for layout in (before, after):
                work = sorted(shard["fixture_work_ns"] for shard in layout["shards"])
                self.assertEqual(layout["p95_shard_fixture_work_ns"], (3 * work[-2] + work[-1]) // 4)
            for metric in ("p95_shard_fixture_work_ns", "max_shard_fixture_work_ns", "max_prewarm_pair_sampled_rss_kib"):
                self.assertLess(after[metric], before[metric])
            (directory / "full-result-2-linux-compiler-1").mkdir()
            new_output = directory.parent / "rerun.json"
            self.assertIn("1/16", compiler_shards.collect_results(root, directory, new_output))
            self.assertFalse(new_output.exists())
            with patch.dict(os.environ, {"GITHUB_RUN_ATTEMPT": "1"}):
                mutated = {**receipt["build_identity"], "compiler_sha256": "0" * 64}
                first.write_text(json.dumps({**receipt, "build_identity": mutated}), encoding="utf-8")
                with self.assertRaisesRegex(ValueError, "origins differ"):
                    compiler_shards.collect_results(root, directory, new_output)

    def test_equal_costs_prefer_shared_imports_and_keep_an_equivalent_inventory(self):
        entries = [*(f"tests/fixture_{i:02}.ouro" for i in range(30)), "tests/source_span_tests.ouro"]
        costs = dict.fromkeys(entries, 10)
        imports = {entry: set() for entry in entries}
        self.assertEqual(compiler_shards.balanced_fixture_order(entries, costs, imports), entries)
        imports[entries[3]].add("tools/common.ouro")
        imports[entries[15]].add("tools/common.ouro")
        changed = compiler_shards.balanced_fixture_order(entries, costs, imports)
        self.assertEqual(changed.index(entries[3]) % 15, changed.index(entries[15]) % 15)
        self.assertEqual(compiler_shards.balanced_fixture_order(changed, costs, imports), changed)

    def scheduled_receipts(self, root):
        rows = [(f"case_{index}", f"tests/case_{index}.ouro") for index in range(31)]
        rows.append(("source_spans", "tests/source_span_tests.ouro"))
        (root / "tests").mkdir()
        for _, name in rows:
            (root / name).touch()
        catalog = root / "tools/test/suites.ouro"
        catalog.parent.mkdir(parents=True)
        catalog.write_text("def compiler_check_suite_fixtures : List SuiteFixture :=\n["
                           + ",\n".join(f'MkSuiteFixture "{name}" "{path}" Z SuiteGoldenNone' for name, path in rows)
                           + "];\n", encoding="utf-8")
        plan = compiler_shards.fixture_plan(root)
        env = {"GITHUB_RUN_ID": "17", "GITHUB_RUN_ATTEMPT": "2", "GITHUB_SHA": "a" * 40,
               ci_results.PLAN_ENV: "b" * 64, ci_results.COMPILER_ENV: "c" * 64}
        for index, (gate, entries) in enumerate(plan.items(), start=1):
            group = f"compiler-{index}"
            profile = {
                "kind": compiler_shards.FIXTURE_REPORT_KIND, "gate": gate, "status": "pass", "returncode": 0,
                "fixture_ids": entries, "completed_fixture_ids": entries, "inventory_sha256": hash_json(rows),
                "run_id": env["GITHUB_RUN_ID"], "run_attempt": env["GITHUB_RUN_ATTEMPT"],
                "revision": env["GITHUB_SHA"], "plan_digest": env[ci_results.PLAN_ENV],
                "fixture_costs": [{"fixture": entry, "prepare_ns": 100 if index == 1 else 10, "run_ns": 1}
                                  for entry in entries],
            }
            receipt = {
                "kind": ci_results.REPORT_KIND, "profile": "nightly", "group": group,
                "job_id": f"linux-{group}", "workflow_job": "validation", "tested_sha": env["GITHUB_SHA"],
                "plan_digest": env[ci_results.PLAN_ENV], "pass": True, "preparation": [], "not_run": [],
                "informational_skips": [], "blocking_failures": [],
                "build_identity": {"compiler_sha256": env[ci_results.COMPILER_ENV],
                                   "run_id": env["GITHUB_RUN_ID"], "run_attempt": env["GITHUB_RUN_ATTEMPT"]},
                "gates": [{"name": gate, "blocking": True, "status": "pass", "returncode": 0,
                           "fixture_ids": entries, "compiler_shard_profile": profile}],
            }
            path = root / "results" / f"full-result-2-linux-{group}" / "ci-summary.json"
            path.parent.mkdir(parents=True)
            path.write_text(json.dumps(receipt), encoding="utf-8")
        return env, plan, catalog

    def test_scheduled_profile_cli_publishes_all_native_reports_and_candidate(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            env, plan, catalog = self.scheduled_receipts(root)
            original = catalog.read_bytes()
            output = root / "profile.json"
            for name in ("full-result-1-linux-compiler-1", "full-result-2-windows-compiler-16"):
                (root / "results" / name).mkdir()
                (root / "results" / name / "ci-summary.json").write_text("invalid JSON", encoding="utf-8")
            args = ["compiler_shards.py", "--collect-results", str(root / "results"), "--out", str(output)]
            with (patch.dict(os.environ, env, clear=True), patch.object(sys, "argv", args),
                  patch.object(compiler_shards, "ROOT", root), patch("ci_results.checked_commit", return_value=env["GITHUB_SHA"]),
                  contextlib.redirect_stdout(io.StringIO()) as stdout):
                self.assertEqual(compiler_shards.main(), 0)
            profile = json.loads(output.read_bytes())
            self.assertIn("16 shards and 32 fixtures", stdout.getvalue())
            self.assertEqual(profile["kind"], compiler_shards.PROFILE_REPORT_KIND)
            self.assertEqual(profile["run_attempt"], "2")
            self.assertEqual([report["fixture_ids"] for report in profile["reports"]], list(plan.values()))
            candidate = profile["candidate"]
            self.assertEqual([candidate[gate] for gate in plan],
                             [shard["fixture_ids"] for shard in profile["model"]["balanced"][-1]["shards"]])
            heavy = set(plan["compiler-checking-1"])
            self.assertTrue(all(len(heavy.intersection(entries)) <= 1 for entries in candidate.values()))
            self.assertEqual(candidate["compiler-checking-16"], plan["compiler-checking-16"])
            self.assertCountEqual([path for entries in candidate.values() for path in entries],
                                  [path for entries in plan.values() for path in entries])
            self.assertEqual(catalog.read_bytes(), original)

    def test_scheduled_profile_does_not_fall_back_without_identity(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            env, _, _ = self.scheduled_receipts(root)
            del env[ci_results.PLAN_ENV]
            env["GITHUB_EVENT_NAME"] = "schedule"
            output = root / "profile.json"
            args = ["compiler_shards.py", "--collect-results", str(root / "results"), "--out", str(output)]
            with (patch.dict(os.environ, env, clear=True), patch.object(sys, "argv", args),
                  patch.object(compiler_shards, "ROOT", root), patch("ci_results.checked_commit"),
                  contextlib.redirect_stderr(io.StringIO()) as stderr):
                self.assertEqual(compiler_shards.main(), 1)
            self.assertIn("requires the Full plan and Linux compiler SHA-256", stderr.getvalue())
            self.assertFalse(output.exists())

    def test_scheduled_profile_rejects_incomplete_or_incompatible_current_receipts(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            env, plan, _ = self.scheduled_receipts(root)
            directory = root / "results"
            first = directory / "full-result-2-linux-compiler-1" / "ci-summary.json"
            original = first.read_bytes()
            output = root / "profile.json"
            collect = compiler_shards.collect_results
            native_costs = [{"fixture": entry, "check_ns": 3, "build_ns": 4, "run_ns": 5}
                            for entry in plan["compiler-checking-1"]]
            with patch("ci_results.checked_commit", return_value=env["GITHUB_SHA"]):
                with self.assertRaisesRegex(ValueError, "0/16.*attempt 3"):
                    collect(root, directory, output, {**env, "GITHUB_RUN_ATTEMPT": "3"})
                first.unlink()
                with self.assertRaisesRegex(ValueError, "15/16.*missing shards 1"):
                    collect(root, directory, output, env)
                for embedded, changes, message in (
                    (False, {"pass": False}, "failed or incomplete"),
                    (False, {"plan_digest": "d" * 64}, "wrong report kind"),
                    (True, {"run_id": "18"}, "differs from the current attempt"),
                    (True, {"run_attempt": "1"}, "differs from the current attempt"),
                    (True, {"revision": "d" * 40}, "differs from the current attempt"),
                    (True, {"inventory_sha256": "d" * 64}, "incompatible compiler shard report"),
                    (True, {"fixture_costs": None, "timing_error": "stale fixture logs"}, "stale fixture logs"),
                    (True, {"fixture_costs": None, "native_fixture_costs": native_costs,
                            "timing_error": "fixture prewarm did not complete"}, "fixture prewarm did not complete"),
                    (True, {"fixture_costs": None, "native_fixture_costs": native_costs}, "no complete native fixture timings"),
                    (True, {"fixture_costs": []}, "missing compiler fixture measurements"),
                ):
                    with self.subTest(changes=changes):
                        receipt = json.loads(original)
                        target = receipt["gates"][0]["compiler_shard_profile"] if embedded else receipt
                        target.update(changes)
                        first.write_text(json.dumps(receipt), encoding="utf-8")
                        with self.assertRaisesRegex(ValueError, message):
                            collect(root, directory, output, env)
                        self.assertFalse(output.exists())

    def test_fixture_timings_separate_parallel_prewarm_from_serial_check_build_and_run(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            index = {"first": "first.ouro", "next": "next.ouro"}
            (root / "next.golden").touch()
            base = 1_000_000_000
            epoch = 1_700_000_000 * base
            device = root.stat().st_dev
            for name, offset in (("first.check", 2), ("first.build", 3), ("first.err", 4),
                                 ("next.check", 5), ("next.build", 7), ("next.err", 8), ("next.diff", 9)):
                artifact = root / name
                artifact.touch()
                os.utime(artifact, ns=(epoch, epoch + offset * base))
            timing = compiler_shards.FixtureTiming(
                start=compiler_shards.PhaseClockReading(epoch, base, base, device),
                finish=compiler_shards.PhaseClockReading(epoch + 10 * base, 11 * base, 11 * base, device),
                native_interval=(base, 11 * base),
            )
            phases = compiler_shards.fixture_metrics(root, root, index, passed=True, timing=timing,
                                                    prewarmed={"first.ouro": 5 * base, "next.ouro": 4 * base},
                                                    prewarm_ns=6 * base)
            self.assertNotIn("native_fixture_costs", phases)
            self.assertEqual(phases["fixture_costs"], [
                {"fixture": "first.ouro", "prewarm_ns": 5 * base, "check_ns": 2 * base, "build_ns": base,
                 "prepare_ns": 8 * base, "run_ns": base},
                {"fixture": "next.ouro", "prewarm_ns": 4 * base, "check_ns": base, "build_ns": 2 * base,
                 "prepare_ns": 7 * base, "run_ns": 2 * base},
            ])
            self.assertEqual((phases["prewarm_s"], phases["prepare_s"], phases["run_s"], phases["native_suite_s"]),
                             (6, 12, 3, 10))
            profiled = compiler_shards.fixture_metrics(
                root, root, index, passed=True, timing=timing,
                prewarmed={"first.ouro": 5 * base, "next.ouro": 4 * base}, prewarm_ns=6 * base,
                prewarm_rss={"first.ouro": 700},
                rss_samples=[(2 * base, 3 * base, 600), (4 * base, 6 * base, 9000), (6 * base, 7 * base, 450)])
            self.assertEqual([row["sampled_peak_rss_kib"] for row in profiled["fixture_costs"]], [700, 450])

    def test_incomplete_prewarm_preserves_only_valid_native_fixture_costs(self):
        second = 1_000_000_000
        epoch = 1_700_000_000 * second
        fixtures = {"first": "first.ouro", "next": "next.ouro"}
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            device = root.stat().st_dev
            finish = compiler_shards.PhaseClockReading(epoch + 10 * second, 11 * second, 11 * second, device)
            timing = compiler_shards.FixtureTiming(
                start=compiler_shards.PhaseClockReading(epoch, second, second, device),
                finish=finish, native_interval=(second, 11 * second),
            )
            for name, offset in (("first.check", 2), ("first.build", 3), ("first.err", 4),
                                 ("next.check", 5), ("next.build", 7), ("next.err", 8)):
                artifact = root / name
                artifact.touch()
                os.utime(artifact, ns=(epoch, epoch + offset * second))

            def measure(current, *, passed=True):
                return compiler_shards.fixture_metrics(
                    root, root, fixtures, passed=passed, timing=current, prewarmed=None, prewarm_ns=6 * second,
                    prewarm_rss={"first.ouro": 9000, "next.ouro": 9001}, rss_samples=[(2 * second, 3 * second, 420)],
                )

            self.assertEqual(measure(timing), {
                "fixture_costs": None, "prepare_s": None, "run_s": None,
                "timing_error": "fixture prewarm did not complete", "prewarm_s": 6, "native_suite_s": 10,
                "native_fixture_costs": [
                    {"fixture": "first.ouro", "check_ns": 2 * second, "build_ns": second, "run_ns": second,
                     "sampled_peak_rss_kib": 420},
                    {"fixture": "next.ouro", "check_ns": second, "build_ns": 2 * second, "run_ns": second},
                ],
            })
            shifted = replace(timing, finish=replace(finish, mtime_ns=finish.mtime_ns + second))
            bad_clock = measure(shifted)
            (root / "next.err").unlink()
            bad_log = measure(timing)
            for report, reason in ((bad_clock, "differs from monotonic interval"), (bad_log, "next.err")):
                self.assertNotIn("native_fixture_costs", report)
                self.assertIsNone(report["fixture_costs"])
                self.assertIn(reason, report["timing_error"])
            with patch.object(compiler_shards, "fixture_phase_costs") as read_phases:
                failed = measure(timing, passed=False)
            read_phases.assert_not_called()
            self.assertNotIn("native_fixture_costs", failed)
            self.assertIsNone(failed["fixture_costs"])

    def test_fixture_clock_retries_delayed_reads(self):
        tick = compiler_shards.PHASE_CLOCK_QUANTUM_NS
        marker = Mock(spec=Path)
        marker.stat.return_value = SimpleNamespace(st_mtime_ns=40, st_dev=1)
        readings = [0, tick + 1, 2 * tick, 3 * tick + 1, 4 * tick, 5 * tick + 1, 6 * tick, 7 * tick]
        with (patch.object(compiler_shards.time, "perf_counter_ns", side_effect=readings),
              patch.object(compiler_shards.time, "sleep") as pause):
            reading = compiler_shards.read_phase_clock(marker)
        self.assertEqual(reading, compiler_shards.PhaseClockReading(40, 6 * tick, 7 * tick, 1))
        self.assertEqual(marker.write_bytes.call_count, 4)
        self.assertEqual(pause.call_count, 3)
        marker.stat.assert_called_once_with()

    def test_fixture_clock_excludes_metadata_read_delay(self):
        marker = Mock(spec=Path)
        now = 0

        def delayed_stat():
            nonlocal now
            now += compiler_shards.PHASE_CLOCK_QUANTUM_NS + 1
            return SimpleNamespace(st_mtime_ns=10, st_dev=1)

        marker.stat.side_effect = delayed_stat
        with patch.object(compiler_shards.time, "perf_counter_ns", side_effect=lambda: now):
            reading = compiler_shards.read_phase_clock(marker)
        self.assertEqual(reading, compiler_shards.PhaseClockReading(10, 0, 0, 1))
        marker.write_bytes.assert_called_once_with(b"phase clock\n")
        marker.stat.assert_called_once_with()

    def test_fixture_clock_rejects_persistent_delay_and_clock_regression(self):
        tick = compiler_shards.PHASE_CLOCK_QUANTUM_NS
        deadline = tick + 1 + compiler_shards.PHASE_CLOCK_RETRY_WINDOW_NS
        for readings, attempts, diagnostic in (
            ([0, tick + 1, 2 * tick, deadline], 2, f"attempts=2, last write {deadline - 2 * tick} ns"),
            ([0, tick + 1, deadline], 1, f"attempts=1, last write {tick + 1} ns"),
            ([1, 0], 1, "moved backwards by 1 ns"),
        ):
            with self.subTest(readings=readings):
                marker = Mock(spec=Path)
                with (patch.object(compiler_shards.time, "perf_counter_ns", side_effect=readings),
                      patch.object(compiler_shards.time, "sleep"),
                      self.assertRaisesRegex(ValueError, diagnostic)):
                    compiler_shards.read_phase_clock(marker)
                self.assertEqual(marker.write_bytes.call_count, attempts)
                marker.stat.assert_not_called()

    def test_fixture_clock_stops_a_sampler_interrupted_during_start(self):
        stopped = Event()
        sampler = Mock(ident=1)
        sampler.start.side_effect = KeyboardInterrupt
        sampler.join.side_effect = lambda: self.assertTrue(stopped.is_set())
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            with (patch.object(compiler_shards, "Event", return_value=stopped),
                  patch.object(compiler_shards, "Thread", return_value=sampler),
                  self.assertRaises(KeyboardInterrupt), compiler_shards.observe_fixture_timing(root, root, {})):
                self.fail("started the native runner after interruption")
            sampler.join.assert_called_once_with()
            self.assertFalse(any(root.glob(".phase-clock-*")))

    def test_fixture_timings_correct_windows_clock_drift(self):
        second = 1_000_000_000
        millisecond = 1_000_000
        epoch, base = 1_700_000_000 * second, second
        fs_span = 3_646_965_781_500
        monotonic_min, monotonic_max = 3_647_135_403_200, 3_647_136_007_200
        elapsed = (monotonic_min + monotonic_max) // 2
        entries = {"first": "first.ouro", "next": "next.ouro"}
        first_end = base + 500 * second

        def filesystem_time(offset):
            return epoch + fs_span * offset // elapsed

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            device = root.stat().st_dev
            start_ns, finish_ns = base + millisecond, base + monotonic_min - millisecond
            timing = compiler_shards.FixtureTiming(
                start=compiler_shards.PhaseClockReading(epoch, base, base, device),
                finish=compiler_shards.PhaseClockReading(
                    epoch + fs_span, base + monotonic_min, base + monotonic_max, device),
                checkpoints=[
                    compiler_shards.PhaseClockReading(filesystem_time(offset), base + offset, base + offset, device)
                    for offset in range(30 * second, elapsed, 30 * second)
                ],
                native_interval=(start_ns, finish_ns),
            )
            timestamps = dict(zip(("first.check", "first.build", "first.err", "next.check", "next.build", "next.err"),
                                  (100, 480, 500, 1800, 3000, 3646), strict=True))

            def stamp(path):
                return filesystem_time(timestamps[path.name] * second), epoch, device, 0, 0

            with patch.object(compiler_shards, "fixture_log_stamp", side_effect=stamp):
                report = compiler_shards.fixture_metrics(
                    root, root, entries, passed=True, timing=timing, prewarmed={"first.ouro": second},
                    prewarm_ns=second, rss_samples=[
                        (first_end - 250 * millisecond, first_end - 225 * millisecond, 420),
                        (first_end - 10 * millisecond, first_end - 5 * millisecond, 9000),
                        (first_end + 5 * millisecond, first_end + 10 * millisecond, 9000),
                        (first_end + 225 * millisecond, first_end + 250 * millisecond, 380),
                    ])
            self.assertIsNone(report["timing_error"])
            first, next_row = report["fixture_costs"]
            self.assertEqual([first["sampled_peak_rss_kib"], next_row["sampled_peak_rss_kib"]], [420, 380])
            for row, expected in ((first, (100 * second - millisecond, 380 * second, 20 * second)),
                                  (next_row, (1300 * second, 1200 * second, 646 * second))):
                for key, duration in zip(("check_ns", "build_ns", "run_ns"), expected, strict=True):
                    self.assertLessEqual(abs(row[key] - duration), 2)
                self.assertEqual(row["prepare_ns"], row["prewarm_ns"] + row["check_ns"] + row["build_ns"])
            self.assertEqual(report["native_suite_s"], (finish_ns - start_ns) / second)
            self.assertAlmostEqual(report["prepare_s"] + report["run_s"] - report["prewarm_s"],
                                   3646 - millisecond / second, places=8)
            self.assertLessEqual(report["prepare_s"] + report["run_s"] - report["prewarm_s"], report["native_suite_s"])

    def test_fixture_clock_rss_excludes_scan_crossing_coarse_checkpoint(self):
        second = 1_000_000_000
        tick = compiler_shards.PHASE_CLOCK_QUANTUM_NS
        epoch = 1_700_000_000 * second
        checkpoint = 30 * second
        entries = {"first": "first.ouro", "next": "next.ouro"}

        def monotonic(offset):
            return offset * 10_000_000 // 9_999_534

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            device = root.stat().st_dev
            start, middle, finish = [
                compiler_shards.PhaseClockReading(epoch + offset, monotonic(offset), monotonic(offset), device)
                for offset in (0, checkpoint, 2 * checkpoint)
            ]
            timing = compiler_shards.FixtureTiming(start=start, finish=finish, checkpoints=[middle],
                                                   native_interval=(start.after_ns, finish.before_ns))
            for name, offset in (("first.check", 5), ("first.build", 10), ("first.err", 30),
                                 ("next.check", 40), ("next.build", 50), ("next.err", 58)):
                artifact = root / name
                artifact.touch()
                os.utime(artifact, ns=(epoch, epoch + offset * second))

            old_upper_bound = middle.after_ns + tick
            actual_boundary = monotonic(checkpoint + tick - 1)
            scan = (old_upper_bound + 1, old_upper_bound + 5_000_000, 9000)
            self.assertLess(scan[0], actual_boundary)
            self.assertLess(actual_boundary, scan[1])
            costs = compiler_shards.fixture_phase_costs(
                root, root, entries, timing=timing, prewarmed={},
                rss_samples=[(20 * second, 21 * second, 420), scan, (31 * second, 32 * second, 380)],
            )
            self.assertEqual([row["sampled_peak_rss_kib"] for row in costs], [420, 380])
            self.assertEqual(costs[0]["prepare_ns"] + costs[0]["run_ns"], middle.midpoint_ns)

    def test_fixture_clock_rejects_bad_intermediate_readings(self):
        second = 1_000_000_000
        epoch = 1_700_000_000 * second
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            device = root.stat().st_dev
            start, first, next_reading, finish = [
                compiler_shards.PhaseClockReading(epoch + offset * second, offset * second, offset * second, device)
                for offset in (0, 30, 60, 90)
            ]
            for checkpoints, diagnostic in (
                ([replace(first, mtime_ns=first.mtime_ns + second), next_reading], "differs from monotonic interval"),
                ([replace(first, mtime_ns=first.mtime_ns - second), next_reading], "differs from monotonic interval"),
                ([replace(first, device=device + 1), next_reading], "filesystem changed"),
                ([next_reading, first], "readings are out of order"),
                ([replace(first, after_ns=first.before_ns + second), next_reading], "imprecise monotonic"),
                ([], "missing phase clock checkpoint"),
            ):
                with self.subTest(diagnostic=diagnostic, checkpoints=checkpoints):
                    timing = compiler_shards.FixtureTiming(start=start, finish=finish, checkpoints=checkpoints,
                                                           native_interval=(0, 90 * second))
                    with self.assertRaisesRegex(ValueError, diagnostic):
                        compiler_shards.fixture_phase_costs(root, root, {}, timing=timing, prewarmed={})

    def test_fixture_clock_rejects_reused_stale_future_unordered_and_missing_logs(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            entries = {"case": "case.ouro"}
            (root / "case.golden").touch()
            second = 1_000_000_000
            epoch = 1_700_000_000 * second
            device = root.stat().st_dev
            timing = compiler_shards.FixtureTiming(
                start=compiler_shards.PhaseClockReading(epoch, second, second, device),
                finish=compiler_shards.PhaseClockReading(epoch + 10 * second, 11 * second, 11 * second, device),
                checkpoints=[
                    compiler_shards.PhaseClockReading(epoch + 2 * second, 3 * second, 3 * second, device),
                    compiler_shards.PhaseClockReading(epoch + 2 * second, 3_010_000_000, 3_010_000_000, device),
                ],
                native_interval=(second, 11 * second),
            )
            paths = [root / f"case.{suffix}" for suffix in ("check", "build", "err", "diff")]

            def stamp(offsets):
                for path, offset in zip(paths, offsets, strict=True):
                    path.touch()
                    os.utime(path, ns=(epoch, epoch + offset * second))

            def measure():
                return compiler_shards.fixture_phase_costs(root, root, entries, timing=timing, prewarmed={})

            stamp((2, 2, 2, 2))
            self.assertEqual(measure(), [{"fixture": "case.ouro", "prewarm_ns": 0, "check_ns": 2 * second,
                                         "build_ns": 0, "prepare_ns": 2 * second, "run_ns": 0}])
            timing.previous_logs[paths[1]] = compiler_shards.fixture_log_stamp(paths[1])
            with self.assertRaisesRegex(ValueError, "reused phase log case.build"):
                measure()
            timing.previous_logs.clear()

            for offsets, diagnostic in (
                ((-1, 3, 5, 6), "stale or out of order"),
                ((2, 3, 5, 11), "stale or out of order"),
                ((4, 3, 5, 6), "stale or out of order"),
                ((2, 3, 5, 4), "stale golden comparison"),
                ((0, 0, 0, 0), "no measurable fixture duration"),
            ):
                with self.subTest(offsets=offsets):
                    stamp(offsets)
                    with self.assertRaisesRegex(ValueError, diagnostic):
                        measure()
            paths[-1].unlink()
            with self.assertRaisesRegex(FileNotFoundError, "case.diff"):
                measure()

    def test_hosted_child_keeps_verdict_when_phase_clock_jumps_or_fails(self):
        rows = [(f"case_{number}", f"tests/case_{number}.ouro") for number in range(COMPILER_SHARDS - 1)]
        rows.append(("source_spans", "tests/source_span_tests.ouro"))
        child = (
            "from pathlib import Path\n"
            "import sys, time\n"
            "out = Path(sys.argv[1])\n"
            "for phase in ('check', 'build', 'err'):\n"
            "    time.sleep(0.03)\n"
            "    (out / ('case_0.' + phase)).write_bytes(phase.encode())\n"
            "print('COMPILER_CHECK_OK case_0-run')\n"
            "print('COMPILER_CHECK_SUITE: PASS rows=1 out=artifacts')\n"
        )
        original_read = compiler_shards.read_phase_clock
        with tempfile.TemporaryDirectory() as temporary, patch("ci_gate.compiler_fixture_rows", return_value=rows):
            root = Path(temporary)
            for name, offset, failed_read, diagnostic in (
                ("valid", 0, 0, None),
                ("forward", 1_000_000_000, 0, "differs from monotonic interval"),
                ("backward", -1_000_000_000, 0, "differs from monotonic interval"),
                ("start-error", 0, 1, "fixture timing start: cannot record phase marker"),
                ("finish-error", 0, 2, "fixture timing finish: cannot record phase marker"),
            ):
                with self.subTest(case=name):
                    out = root / name
                    count = 0

                    def read(marker, *, failed_read=failed_read, offset=offset):
                        nonlocal count
                        count += 1
                        if count == failed_read:
                            raise OSError("cannot record phase marker")
                        reading = original_read(marker)
                        delta = offset if count == 2 else 0
                        return compiler_shards.PhaseClockReading(reading.mtime_ns + delta, reading.before_ns,
                                                                 reading.after_ns, reading.device)

                    env = {**os.environ, "OURO_TEST_SUITE_DISPLAY_OUT": "artifacts"}
                    with (patch.object(compiler_shards, "ROOT", root), patch.object(compiler_shards, "read_phase_clock", read),
                          patch.object(compiler_shards.sys, "stdout", Mock(buffer=io.BytesIO()))):
                        result = compiler_shards.execute_hosted_shard(
                            [sys.executable, "-B", "-c", child, str(out)], out, 1, env, {}, 0,
                        )
                    report = json.loads((out / "shard.json").read_bytes())
                    self.assertEqual(result, 0)
                    self.assertEqual(report["status"], "pass")
                    self.assertEqual(report["completed_fixture_ids"], [rows[0][1]])
                    self.assertFalse(any(out.glob(".phase-clock-*")))
                    if diagnostic is None:
                        self.assertIsNone(report["timing_error"])
                        self.assertGreater(report["fixture_costs"][0]["prepare_ns"], 0)
                    else:
                        self.assertIn(diagnostic, report["timing_error"])
                        self.assertIsNone(report["fixture_costs"])

    def test_phase_clock_sampler_failure_cleans_marker_and_preserves_elapsed_time(self):
        markers = []
        sampler_failed = Event()
        original_read = compiler_shards.read_phase_clock

        def read(marker):
            markers.append(marker)
            if len(markers) == 3:
                sampler_failed.set()
                raise OSError("phase clock checkpoint unavailable")
            return original_read(marker)

        with tempfile.TemporaryDirectory() as temporary:
            out = Path(temporary)
            with (patch.object(compiler_shards, "PHASE_CLOCK_SAMPLE_INTERVAL_S", 0.005),
                  patch.object(compiler_shards, "read_phase_clock", side_effect=read)):
                with compiler_shards.observe_fixture_timing(out, out, {}) as timing:
                    self.assertTrue(sampler_failed.wait(2))
            self.assertEqual(len(markers), 3)
            self.assertEqual(len(set(markers)), 1)
            self.assertEqual(len(timing.checkpoints), 1)
            self.assertFalse(any(out.glob(".phase-clock-*")))
            report = compiler_shards.fixture_metrics(out, out, {}, passed=True, timing=timing, prewarmed={}, prewarm_ns=0)
            self.assertEqual(report["timing_error"], "fixture timing checkpoint: phase clock checkpoint unavailable")
            self.assertIsNone(report["fixture_costs"])
            self.assertGreater(report["native_suite_s"], 0)

    def test_bounded_worker_observer_keeps_the_exit_status_and_bytes(self):
        from ourosmith.limits import run_limited_bytes

        lifetime = []

        @contextlib.contextmanager
        def observe(pid):
            self.assertGreater(pid, 0)
            lifetime.append("started")
            try:
                yield
            finally:
                lifetime.append("finished")

        result = run_limited_bytes(
            [sys.executable, "-c", "import sys; sys.stdout.buffer.write(b'observed'); sys.exit(7)"],
            timeout_s=10, memory_mb=512, observe_process=observe)
        self.assertEqual((result.status, result.returncode, result.stdout), ("ok", 7, b"observed"))
        self.assertEqual(lifetime, ["started", "finished"])

    def test_completed_fixture_ids_require_exact_native_stdout_and_exit(self):
        rows = [(f"fixture_{i}", f"tests/fixture_{i}.ouro") for i in range(16)]
        rows.append(("source_spans", "tests/source_span_tests.ouro"))
        with tempfile.TemporaryDirectory() as temporary, patch("ci_gate.compiler_fixture_rows", return_value=rows):
            out = Path(temporary)
            first, second = "COMPILER_CHECK_OK fixture_0-run", "COMPILER_CHECK_OK fixture_15-run"
            terminal = "COMPILER_CHECK_SUITE: PASS rows=2 out=artifacts"
            for output, code, want, completed in (
                ([first, second, terminal], 0, 0, [0, 15]), ([first, terminal], 0, 1, [0]),
                ([first, first, terminal], 0, 1, [0, 0]), ([second, first, terminal], 0, 1, [15, 0]),
                ([first, second, terminal, "extra"], 0, 1, [0, 15]), ([first, second], 0, 1, [0, 15]),
                ([first, second, terminal], 2, 2, [0, 15]),
            ):
                with self.subTest(output=output, code=code):
                    raw = ("\n".join(output) + "\n").encode()
                    stream = io.BytesIO()
                    with (patch.object(compiler_shards.subprocess, "Popen") as run,
                          patch.object(compiler_shards.sys, "stdout", Mock(buffer=stream)),
                          contextlib.redirect_stderr(io.StringIO())):
                        proc = run.return_value.__enter__.return_value
                        proc.stdout, proc.wait.return_value = io.BytesIO(raw), code
                        self.assertEqual(compiler_shards.execute_hosted_shard(
                            ["runner"], out, 1, {"OURO_TEST_SUITE_DISPLAY_OUT": "artifacts"}, {}, 0), want)
                    result = json.loads((out / "shard.json").read_bytes())
                    self.assertEqual(result["status"], "pass" if want == 0 else "failed")
                    self.assertEqual(result["completed_fixture_ids"], [rows[i][1] for i in completed])
                    self.assertEqual(stream.getvalue(), raw)

    def test_isolated_copies_prepare_each_parent_once(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            source = root / "source"
            paths = ("std/first.ouro", "tools/worker.ouro", "std/second.ouro")
            for relative in paths:
                path = source / relative
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(relative, encoding="utf-8")
            inventory = b"\0".join(path.encode() for path in paths) + b"\0"
            with patch("local_scheduler.subprocess.check_output", return_value=inventory):
                snapshot = CheckoutSnapshot(source)
            destinations = (root / "first", root / "second")
            with (patch.object(Path, "mkdir", autospec=True, side_effect=Path.mkdir) as mkdir,
                  ThreadPoolExecutor(max_workers=2) as pool):
                list(pool.map(snapshot.copy_to, destinations))
            for checkout in destinations:
                self.assertEqual([call.args[0] for call in mkdir.call_args_list
                                  if call.args[0].parent == checkout], [checkout / "std", checkout / "tools"])
                self.assertEqual([(checkout / path).read_text(encoding="utf-8") for path in paths], list(paths))

            (destinations[0] / paths[0]).write_text("private edit", encoding="utf-8")
            self.assertEqual((destinations[1] / paths[0]).read_text(encoding="utf-8"), paths[0])
            (source / paths[0]).write_text("current input", encoding="utf-8")

            interrupted = root / "interrupted"
            make_directory = Path.mkdir

            def fail_second_parent(path, *args, **kwargs):
                if path == interrupted / "tools":
                    raise PermissionError("cannot create tool directory")
                return make_directory(path, *args, **kwargs)

            with (patch.object(Path, "mkdir", autospec=True, side_effect=fail_second_parent),
                  self.assertRaisesRegex(PermissionError, "cannot create tool directory")):
                snapshot.copy_to(interrupted)
            self.assertEqual((interrupted / paths[0]).read_text(encoding="utf-8"), "current input")
            self.assertFalse((interrupted / paths[2]).exists())

            retry = root / "retry"
            snapshot.copy_to(retry)
            self.assertEqual((retry / paths[0]).read_text(encoding="utf-8"), "current input")
            self.assertEqual([(retry / path).read_text(encoding="utf-8") for path in paths[1:]], list(paths[1:]))

    def test_prepared_runner_requires_current_inputs_and_manifest(self):
        inputs = {"sources": {"tools/test/main.ouro": "digest"}, "fuel": 60000}
        with (tempfile.TemporaryDirectory() as temporary,
              patch("ourosmith.native.receipt_for", return_value=({"inputs": inputs}, [], {})) as receipt,
              patch("ouro_build.load_config") as config,
              patch("native_tool_build.tool_inputs", return_value=([], inputs)) as current):
            root = Path(temporary)
            runner = root / "ouro-test-suite"
            compiler = root / "ouro1"
            manifest = root / "ouro-test-suite.sources"
            manifest.write_text("tools/test/main.ouro\n", encoding="utf-8")
            compiler_shards.verify_prepared_runner(runner, runner, compiler)
            parse_bytes = receipt.call_args.kwargs["parse_bytes"]
            self.assertTrue(callable(parse_bytes))
            receipt.assert_called_once_with(runner, "tools/test/main.ouro", compiler, parse_bytes=parse_bytes)
            current.assert_called_once_with("tools/test/main.ouro", compiler, 60000, config.return_value,
                                            parse_bytes=parse_bytes)
            manifest.write_text("tests/other.ouro\n", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "prepared test runner inputs differ"):
                compiler_shards.verify_prepared_runner(runner, runner, compiler)
            manifest.write_text("tools/test/main.ouro\n", encoding="utf-8")
            current.return_value = ([], {**inputs, "fuel": 16000})
            with self.assertRaisesRegex(ValueError, "prepared test runner inputs differ"):
                compiler_shards.verify_prepared_runner(runner, runner, compiler)

    def test_windows_prewarm_checks_the_logical_runner_receipt(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            out = root / "_build/compiler_check_suite_5"
            out.mkdir(parents=True)
            runner = out / "ouro-test-suite.exe"
            runner.touch()
            wrapper = root / "scripts/build_tool.sh"
            wrapper.parent.mkdir()
            wrapper.touch()
            env = {"OURO_C_BUILD_DIR": "_build/c", "OURO_TEST_BUILD": str(wrapper), JOBS_ENV: "4", MEMORY_ENV: "12288",
                   COMPILER_SHARD_C_WORKERS_ENV: "4",
                   SHARD_PREWARM_ENV: "1", SUITE_CACHE_MISS_ENV: "true", ci_results.PLAN_ENV: "a" * 64,
                   "GITHUB_ACTIONS": "true", "GITHUB_EVENT_NAME": "schedule", "GITHUB_JOB": "validation", "RUNNER_OS": "Windows"}
            config = Mock()
            config.get_bool.return_value = True
            config.path.return_value = root / "_cache/ouro"
            windows = SimpleNamespace(cpu_affinity_masks=lambda: (1, 2, 4, 8))

            def check(argv, *, env, **_):
                with (patch.dict(os.environ, env, clear=True), patch("local_scheduler.cpu_capacity", return_value=1),
                      contextlib.redirect_stderr(io.StringIO()) as stderr):
                    try:
                        code = native_tool_build.main(argv[2:])
                    except SystemExit as error:
                        code = error.code
                return SimpleNamespace(status="ok", returncode=code, stdout=b"", stderr=stderr.getvalue().encode())

            with (patch.dict(os.environ, env, clear=True), patch.object(compiler_shards, "ROOT", root),
                  patch.object(sys, "platform", "win32"), patch.dict(sys.modules, {"ourosmith.windows_job": windows}),
                  patch.object(compiler_shards, "available_memory_mib", return_value=12288),
                  patch.object(compiler_shards, "bounded_jobs", return_value=4),
                  patch.object(native_tool_build, "configure_native_stack"),
                  patch.object(native_tool_build, "build_tool", return_value={"current": False}) as receipt,
                  patch("ouro_build.load_config", return_value=config), patch("ouro_build.cache_build_access"),
                  patch("ouro_build.trim_cache"), patch("ourosmith.limits.run_limited_bytes", side_effect=check) as verify,
                  patch.object(compiler_shards, "execute_hosted_shard", return_value=17) as canonical):
                self.assertEqual(compiler_shards.run_hosted_shard(runner, out, "5/16"), 17)
                diagnostic = dict(env, FULL="false", GITHUB_EVENT_NAME="workflow_dispatch", COMPILER_SHA256="b" * 64)
                del diagnostic[ci_results.PLAN_ENV]
                with patch.dict(os.environ, diagnostic, clear=True):
                    self.assertEqual(compiler_shards.run_hosted_shard(runner, out, "5/16"), 17)
            self.assertEqual(verify.call_count, 2)
            self.assertEqual(receipt.call_count, 2)
            for attempt in verify.call_args_list:
                child = attempt.kwargs["env"]
                self.assertEqual((child[JOBS_ENV], child[MEMORY_ENV]), ("1", "3072"))
                self.assertNotIn(COMPILER_SHARD_C_WORKERS_ENV, child)
            self.assertEqual([log.read_text(encoding="utf-8") for log in out.glob("prewarm-*/fallback.log")],
                             ["runner cache evidence differs (ok, rc=1)\n"] * 2)
            self.assertEqual(verify.call_args.args[0],
                             [sys.executable, "scripts/native_tool_build.py", "tools/test/main.ouro",
                              str(out / "ouro-test-suite"), "--compiler", str(root / "_build/c/ouro1"), "--check"])
            self.assertEqual(canonical.call_args.args[0][0], str(runner))
            self.assertEqual(canonical.call_args.args[3][COMPILER_SHARD_C_WORKERS_ENV], "4")
            self.assertIsNone(canonical.call_args.args[4])

    @unittest.skipUnless(os.name == "nt", "Windows log reader cleanup")
    def test_windows_job_closes_before_joining_a_partially_started_log_pool(self):
        from ourosmith.limits import run_limited_bytes

        job = Mock(name="fixture")
        job.name = "fixture"
        proc = Mock(stdout=io.BytesIO(), stderr=io.BytesIO())
        proc.poll.side_effect = (None, 1)
        reader_pool = Mock()
        reader_pool.submit.side_effect = (Mock(), RuntimeError("no second log reader"))

        @contextlib.contextmanager
        def pool(*, max_workers):
            self.assertEqual(max_workers, 2)
            try:
                yield reader_pool
            finally:
                job.close.assert_called_once()
                proc.kill.assert_called_once()
                proc.wait.assert_called_once_with(timeout=10)

        with (patch("ourosmith.windows_job.Job", return_value=job), patch.object(subprocess, "Popen", return_value=proc),
              patch("ourosmith.limits.ThreadPoolExecutor", side_effect=pool)):
            result = run_limited_bytes([sys.executable], timeout_s=1, memory_mb=64, windows_cpu_mask=1,
                                       output_files=(io.BytesIO(), io.BytesIO()))
        self.assertEqual(result.status, "spawn-error")
        self.assertIn(b"no second log reader", result.stderr)

    @unittest.skipUnless(os.name == "nt", "Windows fixture Job Object")
    def test_windows_prewarm_caps_both_binary_logs_and_keeps_the_exit_code(self):
        from ourosmith.limits import run_limited_bytes
        from ourosmith.windows_job import cpu_affinity_masks

        mask = cpu_affinity_masks()[0]
        output = b"\x00\xff\r\n0123456789"
        error = b"\xff\x00\r\nabcdefghij"
        source = f"import sys\nsys.stdout.buffer.write({output!r})\nsys.stderr.buffer.write({error!r})\nsys.exit(125)"
        for limit, status in ((8, "output-limit"), (32, "ok")):
            stdout, stderr = io.BytesIO(), io.BytesIO()
            with self.subTest(limit=limit), patch("ourosmith.limits.LOG_STREAM_LIMIT", limit):
                result = run_limited_bytes([sys.executable, "-I", "-B", "-S", "-c", source], timeout_s=10,
                                           memory_mb=256, windows_cpu_mask=mask, output_files=(stdout, stderr))
                self.assertEqual((result.status, result.returncode), (status, 125))
                self.assertEqual((stdout.getvalue(), stderr.getvalue()), (output[:limit], error[:limit]))

    @scheduler_host(4)
    def test_hosted_prewarm_reuses_build_protocol_and_keeps_the_native_verdict(self):
        def exercise(fault, expected_warmed, *, event="pull_request", cache_miss="true", jobs=2,
                     workers=2, memory=None, host_slots=4):
            count = max(2, jobs)
            rows = [(f"case{index}", f"tests/case{index}.ouro") for index in range((count - 1) * 15 + 1)]
            rows.append(("source_spans", "tests/source_span_tests.ouro"))
            names = tuple(f"case{index * 15}" for index in range(count))
            with tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary).resolve()
                wrapper = (root / "scripts/build_tool.sh").as_posix()
                compiler_dir = (root / "_build/c").as_posix()
                state = {"locked": False}

                @contextlib.contextmanager
                def cache_access(_config):
                    state["locked"] = True
                    try:
                        yield
                    finally:
                        state["locked"] = False

                index = COMPILER_SHARDS if fault == "isolated-shard" else 1
                out = root / "_build" / f"compiler_check_suite_{index}"
                out.mkdir(parents=True, exist_ok=True)
                runner = out / "ouro-test-suite"
                shard = f"{index}/{COMPILER_SHARDS}"
                command = [str(runner), "--native-suite=compiler-checking", f"--out={out}", f"--shard={shard}"]
                cache = root.parent if fault == "outside-cache" else root / "_cache/ouro"
                config = Mock()
                config.get_bool.return_value = fault != "disabled"
                config.path.return_value = cache
                worker_started = Barrier(workers)
                dispatch_lock = Lock()
                built = []
                env = {
                    SHARD_PREWARM_ENV: "1", COMPILER_SHARD_C_WORKERS_ENV: str(jobs), JOBS_ENV: str(jobs),
                    MEMORY_ENV: str((memory if memory is not None else jobs * SHARD_MEMORY_MIB) - (fault == "budget")),
                    "GITHUB_ACTIONS": "true", "GITHUB_EVENT_NAME": event,
                    "OURO_TEST_BUILD": wrapper, "OURO_C_BUILD_DIR": compiler_dir,
                    "OURO_JOBS": "1", "OURO_FRONTEND_JOBS": "1", "RAYON_NUM_THREADS": "1",
                }
                if fault == "not-enabled":
                    env.pop(SHARD_PREWARM_ENV)
                if cache_miss is not None:
                    env[SUITE_CACHE_MISS_ENV] = cache_miss
                if fault in {"published", "stale-published"}:
                    env["OURO_CI_PREPARED_TEST"] = "1"
                native_env = {key: value for key, value in env.items() if key not in {SHARD_PREWARM_ENV, SUITE_CACHE_MISS_ENV}}

                def launch(argv, *, cwd, env, **options):
                    self.assertEqual(cwd, root)
                    self.assertEqual(env, native_env)
                    if argv[-1] == "--check":
                        self.assertNotIn("OURO_CI_PREPARED_TEST", env)
                        self.assertTrue(state["locked"])
                        self.assertEqual(argv[1:], ["scripts/native_tool_build.py", "tools/test/main.ouro",
                                                    str(runner), "--compiler", str(Path(compiler_dir) / "ouro1"),
                                                    "--check"])
                        self.assertEqual(options["timeout"], 60)
                        return SimpleNamespace(returncode=int(fault == "stale-runner"))
                    if argv[-1] == "--list":
                        self.assertTrue(state["locked"])
                        self.assertEqual(argv, [*command, "--list"])
                        listing = "".join(f"tests/{name}.ouro\n" for name in names).encode()
                        return SimpleNamespace(returncode=0, stderr=b"",
                                               stdout=listing if fault != "inventory" else b"")
                    self.assertFalse(state["locked"])
                    self.assertEqual(argv, command)
                    self.assertCountEqual(built, names if expected_warmed else ())
                    return SimpleNamespace(returncode=0 if expected_warmed else -9)

                def build(argv, *, cwd, env, timeout_s, memory_mb, observe_process):
                    self.assertTrue(state["locked"])
                    self.assertEqual(cwd, root)
                    name = Path(argv[3]).stem
                    self.assertIn(name, names)
                    self.assertEqual(argv, ["sh", wrapper, f"tests/{name}.ouro", str(out / f"{name}.exe")])
                    self.assertEqual((env[JOBS_ENV], env[MEMORY_ENV], env["OURO_JOBS"],
                                      env["OURO_FRONTEND_JOBS"], env["RAYON_NUM_THREADS"], memory_mb),
                                     ("1", "3072", "1", "1", "1", SHARD_MEMORY_MIB))
                    self.assertEqual(timeout_s, SHARD_PREWARM_TIMEOUT_S)
                    self.assertTrue(callable(observe_process))
                    self.assertNotIn(COMPILER_SHARD_C_WORKERS_ENV, env)
                    self.assertNotIn(SHARD_PREWARM_ENV, env)
                    self.assertNotIn(SUITE_CACHE_MISS_ENV, env)
                    with dispatch_lock:
                        first_wave = len(built) < workers
                        built.append(name)
                    if first_wave:
                        worker_started.wait(timeout=5)
                    failed = fault == "worker" and name == names[0]
                    return SimpleNamespace(status="ok", returncode=int(failed),
                                           stdout=b"build output\n", stderr=b"build error\n")

                @contextlib.contextmanager
                def native(argv, *, cwd, env, stdout):
                    self.assertEqual(stdout, subprocess.PIPE)
                    result = launch(argv, cwd=cwd, env=env)
                    lines = [*(f"COMPILER_CHECK_OK {name}-run" for name in names),
                             f"COMPILER_CHECK_SUITE: PASS rows={len(names)} out={out.as_posix()}"]
                    yield SimpleNamespace(pid=os.getpid(), stdout=io.BytesIO(("\n".join(lines) + "\n").encode()),
                                          wait=lambda: result.returncode)

                with (patch.dict(os.environ, env, clear=True), patch.object(compiler_shards, "ROOT", root),
                      patch.object(compiler_shards.sys, "platform", "win32" if fault == "windows" else "linux"),
                      patch("local_scheduler.cpu_capacity", return_value=host_slots),
                      patch.object(compiler_shards.sys, "stdout", Mock(buffer=io.BytesIO())),
                      patch("ouro_build.load_config", return_value=config),
                      patch("ouro_build.cache_build_access", side_effect=cache_access),
                      patch("ouro_build.trim_cache") as trim,
                      patch("ci_gate.compiler_fixture_rows", return_value=rows),
                      patch.object(compiler_shards, "verify_prepared_runner") as verify,
                      patch.object(compiler_shards.subprocess, "run", side_effect=launch),
                      patch.object(compiler_shards.subprocess, "Popen", side_effect=native) as execute,
                      patch("ourosmith.limits.run_limited_bytes", side_effect=build)):
                    if fault == "stale-published":
                        verify.side_effect = ValueError("published inputs changed")
                        with self.assertRaisesRegex(ValueError, "published inputs changed"):
                            compiler_shards.run_hosted_shard(runner, out, shard)
                        execute.assert_not_called()
                        self.assertFalse((out / "shard.json").exists())
                        return
                    self.assertEqual(compiler_shards.run_hosted_shard(runner, out, shard),
                                     0 if expected_warmed else 137)
                    if fault == "published":
                        verify.assert_called_once_with(runner, runner, Path(compiler_dir) / "ouro1")
                shard_result = json.loads((out / "shard.json").read_text(encoding="utf-8"))
                self.assertEqual(shard_result["status"], "pass" if expected_warmed else "failed")
                if expected_warmed:
                    trim.assert_called_once_with(config)
                    report_path = next(out.glob("prewarm-*/prewarm.json"))
                    report = json.loads(report_path.read_text(encoding="utf-8"))
                    self.assertEqual(report["failed"], [names[0]] if fault == "worker" else [])
                    self.assertEqual(report["schedule"]["jobs"], workers)
                    self.assertEqual(report["schedule"]["peak_tasks"], workers)
                    self.assertEqual(report["schedule"]["peak_memory_mib"], workers * SHARD_MEMORY_MIB)
                    self.assertEqual((report_path.parent / f"{names[0]}.stderr").read_bytes(), b"build error\n")

        for fault, expected_warmed in (
            ("none", True), ("worker", True), ("stale-runner", False), ("inventory", False), ("budget", False),
            ("disabled", False), ("outside-cache", False), ("isolated-shard", False), ("published", True),
            ("stale-published", False),
        ):
            with self.subTest(fault=fault):
                exercise(fault, expected_warmed)

        for event, cache_miss, fault, expected_warmed in (
            ("push", "true", "published", True), ("push", "true", "not-enabled", False),
            ("push", "true", "budget", False), ("push", "true", "isolated-shard", False),
            ("push", None, "none", False), ("push", "false", "none", False),
            ("pull_request", None, "none", False), ("pull_request", "false", "none", False),
            ("schedule", "true", "none", True), ("schedule", "true", "windows", False),
            ("schedule", "false", "none", False),
        ):
            with self.subTest(event=event, cache_miss=cache_miss, fault=fault):
                exercise(fault, expected_warmed, event=event, cache_miss=cache_miss)

        exercise("none", False, jobs=1)
        exercise("none", True, jobs=4, workers=4)
        exercise("none", True, jobs=4, workers=3, memory=3 * SHARD_MEMORY_MIB)
        exercise("none", True, jobs=4, workers=2, host_slots=2)

    @scheduler_host(8)
    def test_native_c_auto_arguments_share_environment_limit(self):
        entry = "tests/case.ouro"

        def emission(_compiler, _units, _fuel, generated, *_args, **_kwargs):
            generated.write_bytes(b"/* C worker probe */\n")
            return "miss"

        with (tempfile.TemporaryDirectory() as temporary, contextlib.redirect_stderr(io.StringIO()),
              patch("local_scheduler.cgroup_memory_mib", return_value=4096),
              patch("local_scheduler.available_memory_mb", return_value=32768),
              patch("frontend_regen.ouro1_usable", return_value=True),
              patch.object(native_tool_build, "configure_native_stack"),
              patch.object(native_tool_build, "tool_inputs", return_value=([entry], {"sources": {}})),
              patch.object(native_tool_build, "prepare_emission", side_effect=emission),
              patch("ouro_build.GCS.materialize_generated_c_shards", return_value=([], {})),
              patch("ouro_build.build_c_executable", side_effect=RuntimeError("recorded C worker count")) as compile_c):
            directory = Path(temporary)
            arguments = [entry, str(directory / "case"), "--compiler", str(directory / "ouro1"),
                         "--no-cache", "--build-dir", str(directory)]
            parent = {JOBS_ENV: "3", MEMORY_ENV: "3840"}
            for requested, budget, expected in (
                ([], {}, 1), (["--jobs", "auto"], {}, 1), (["--jobs", "8"], {}, 8),
                ([], parent, 2), (["--jobs", "auto"], parent, 2), (["--jobs", "8"], parent, 2),
            ):
                with (self.subTest(requested=requested, budget=budget),
                      patch.dict(os.environ, {"OURO_JOBS": "auto", **budget}, clear=True)):
                    compile_c.reset_mock()
                    self.assertEqual(native_tool_build.main([*arguments, *requested]), 1)
                    compile_c.assert_called_once()
                    self.assertEqual(compile_c.call_args.kwargs["jobs"], expected)

    def test_prewarm_dispatch_preserves_the_native_inventory(self):
        names = ["native_source_debug", "native_codegen_phase", "compiler_module_names", "compiler_abi",
                 "compiler_primitive_registry", "source_origin", "quality_jsonrpc"]
        native_order = names.copy()
        preparation_order = [
            "native_source_debug", "native_codegen_phase", "compiler_abi", "source_origin",
            "compiler_module_names", "compiler_primitive_registry", "quality_jsonrpc"]
        self.assertEqual(compiler_shards.prewarm_fixture_order(names), preparation_order)
        self.assertEqual(names, native_order)
        for long_build in preparation_order[:4]:
            with self.subTest(long_build=long_build):
                partial = ["compiler_module_names", "compiler_primitive_registry", long_build, "quality_jsonrpc"]
                self.assertEqual(compiler_shards.prewarm_fixture_order(partial),
                                 [long_build, "compiler_module_names", "compiler_primitive_registry", "quality_jsonrpc"])

    def test_prewarm_cli_rejects_modes_that_own_the_runner_or_verdict(self):
        for extra in (["--verify-with", "ouro1"], ["--native"], ["--suite-probe-failure"], ["--jobs=2"]):
            with (self.subTest(extra=extra),
                  patch.object(sys, "argv", ["compiler_shards.py", "--runner", "runner", "--out", "out",
                                            "--prewarm-shard=1/16", *extra]),
                  contextlib.redirect_stderr(io.StringIO()) as stderr, self.assertRaises(SystemExit) as stopped):
                compiler_shards.main()
            self.assertEqual(stopped.exception.code, 2)
            self.assertIn("--prewarm-shard cannot be combined", stderr.getvalue())

    def test_timing_history_requires_matching_successful_shards(self):
        checks = {"1": ["first", "second"], "2": ["third"]}
        rows = [("first", "tests/first.ouro"), ("third", "tests/third.ouro"), ("second", "tests/second.ouro")]
        inventory_sha256 = hash_json(rows)
        shards = [{"shard": int(name), "pass": True, "returncode": 0, "elapsed_s": 90 if name == "1" else 2,
                   "fixture_rows": expected, "completed_rows": expected} for name, expected in checks.items()]
        report = {"kind": compiler_shards.SHARD_REPORT_KIND, "pass": True, "native": True,
                  "inventory_sha256": inventory_sha256, "shards": shards}
        first, second = shards
        invalid = (
            ("failed report", {**report, "pass": False}),
            ("runner mode", {**report, "native": False}),
            ("legacy report", {key: value for key, value in report.items() if key != "inventory_sha256"}),
            ("fixture path", {**report, "inventory_sha256": hash_json([("first", "tests/moved.ouro"), *rows[1:]])}),
            ("inventory order", {**report, "inventory_sha256": hash_json(rows[::-1])}),
            ("shard order", {**report, "shards": shards[::-1]}),
            ("missing shard", {**report, "shards": [first]}),
            ("boolean shard index", {**report, "shards": [{**first, "shard": True}, second]}),
            ("float shard index", {**report, "shards": [{**first, "shard": 1.0}, second]}),
            ("failed shard", {**report, "shards": [{**first, "pass": False}, second]}),
            ("failed process", {**report, "shards": [{**first, "returncode": 1}, second]}),
            ("boolean return code", {**report, "shards": [{**first, "returncode": False}, second]}),
            ("float return code", {**report, "shards": [{**first, "returncode": 0.0}, second]}),
            ("shard fixture order", {**report, "shards": [{**first, "fixture_rows": checks["1"][::-1]}, second]}),
            ("incomplete shard", {**report, "shards": [{**first, "completed_rows": ["first"]}, second]}),
        )
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)

            def publish(name, raw, mtime):
                directory = root / name
                directory.mkdir(exist_ok=True)
                path = directory / "shards.json"
                path.write_bytes(raw)
                os.utime(path, (mtime, mtime))

            def timings(out):
                return compiler_shards.recent_shard_timings(out, checks, inventory_sha256, native=True)

            other = json.dumps(report).encode()
            publish("run.z-older", other, 100)
            publish("run.a-newer", json.dumps({**report, "shards": [{**first, "elapsed_s": 1}, second]}).encode(), 101)
            publish("run.current", other, 104)
            publish("other-directory", other, 105)
            out = root / "run.current"
            self.assertEqual(timings(out), {"1": 1, "2": 2})
            for label, bad in invalid:
                with self.subTest(label=label):
                    publish("run.invalid", json.dumps(bad).encode(), 102)
                    self.assertEqual(timings(out), {"1": 1, "2": 2})
            for elapsed in (False, 0, -1, "4", float("nan"), float("inf"), 10**400):
                with self.subTest(elapsed=elapsed):
                    bad = {**report, "shards": [{**first, "elapsed_s": elapsed}, second]}
                    publish("run.invalid", json.dumps(bad).encode(), 102)
                    self.assertEqual(timings(out), {"1": 1, "2": 2})
            for field, duplicate in (
                (b'"pass": true', b'"pass": false, "pass": true'),
                (b'"returncode": 0', b'"returncode": 1, "returncode": 0'),
            ):
                with self.subTest(duplicate=duplicate):
                    publish("run.invalid", other.replace(field, duplicate, 1), 102)
                    self.assertEqual(timings(out), {"1": 1, "2": 2})
            publish("run.invalid", b"{", 102)
            publish("run.oversize", other + b" " * compiler_shards.TIMING_REPORT_MAX_BYTES, 103)
            self.assertEqual(timings(out), {"1": 1, "2": 2})
            self.assertIsNone(timings(root / "direct-output"))

            junction = Mock(name="junction")
            junction.name = "run.junction"
            junction.path = str(root / "other-directory")
            junction.is_dir.return_value = True
            junction.stat.return_value = SimpleNamespace(
                st_mode=S_IFDIR, st_file_attributes=FILE_ATTRIBUTE_REPARSE_POINT,
            )
            with os.scandir(root) as entries:
                candidates = [junction, *entries]
            with patch.object(compiler_shards.os, "scandir") as scan:
                scan.return_value.__enter__.return_value = candidates
                self.assertEqual(timings(out), {"1": 1, "2": 2})

            for index in range(compiler_shards.TIMING_REPORT_LIMIT):
                publish(f"run.invalid-{index}", b"{", 106 + index)
            self.assertIsNone(timings(out))

    @scheduler_host(20)
    def test_budgets_preserve_inventory_and_detect_the_same_failure(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            names = [*(f"case_{index}" for index in range(1, COMPILER_SHARDS)), "source_spans"]
            paths = [*(f"tests/{name}.ouro" for name in names[:-1]), "tests/source_span_tests.ouro"]
            suite = root / "tools/test/suites.ouro"
            suite.parent.mkdir(parents=True)
            suite.write_text("def compiler_check_suite_fixtures : List SuiteFixture :=\n["
                             + ",\n".join(f'MkSuiteFixture "{name}" "{path}" Z SuiteGoldenNone'
                                          for name, path in zip(names, paths, strict=True)) + "];\n",
                             encoding="utf-8")
            expected = [f"COMPILER_CHECK_OK {name}-run" for name in names]

            shard_order = list(range(1, COMPILER_SHARDS + 1))

            def exercise(jobs, *, inject_failure=False, memory=SHARD_MEMORY_MIB * COMPILER_SHARDS,
                         out=None, expected_order=shard_order):
                if out is None:
                    out = root / f"result-{jobs}-{inject_failure}-{memory}"
                out.mkdir()
                active = min(jobs, memory // SHARD_MEMORY_MIB, COMPILER_SHARDS)
                barrier = Barrier(active) if active > 1 else None

                @contextlib.contextmanager
                def run(command, *, cwd, env, stdout, stderr):
                    shard = int(command[3].split("=", 1)[1].split("/", 1)[0])
                    self.assertEqual(env["OURO_JOBS"], "1")
                    self.assertEqual(env["OURO_FRONTEND_JOBS"], "1")
                    self.assertEqual(env[MEMORY_ENV], str(SHARD_MEMORY_MIB))
                    self.assertEqual(Path(env["OURO_BUILD_DIR"]), cwd / "_build")
                    self.assertEqual(Path(env["OURO_C_BUILD_DIR"]), cwd / "_build/c")
                    self.assertEqual(Path(env["OURO_CACHE_DIR"]), cwd / "_cache")
                    self.assertEqual(command[4:] == ["--suite-probe-failure"], inject_failure)
                    marker = cwd / "_build/source_spans.progress"
                    with marker.open("x", encoding="utf-8") as stream:
                        stream.write(str(shard))
                    if barrier is not None and shard in expected_order[:active]:
                        barrier.wait(timeout=10)
                    if inject_failure and shard == 2:
                        stderr.write(b"COMPILER_CHECK_FAIL case_2-run exit=1 want=0\n")
                        yield SimpleNamespace(pid=os.getpid(), wait=lambda: 1)
                    else:
                        stdout.write((expected[shard - 1] + "\nCOMPILER_CHECK_SUITE: PASS rows=1 out="
                                      + env["OURO_TEST_SUITE_DISPLAY_OUT"] + "\n").encode())
                        yield SimpleNamespace(pid=os.getpid(), wait=lambda: 0)

                stdout = io.StringIO()
                stderr_bytes = io.BytesIO()
                stderr = io.TextIOWrapper(stderr_bytes, encoding="utf-8")
                try:
                    with (contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr),
                          patch.object(compiler_shards, "ROOT", root),
                          patch.object(compiler_shards, "CheckoutSnapshot") as snapshot,
                          patch.object(compiler_shards.subprocess, "Popen", side_effect=run),
                          patch.object(compiler_shards, "run_tasks", wraps=compiler_shards.run_tasks) as schedule,
                          patch.dict(os.environ, {MEMORY_ENV: str(memory)})):
                        snapshot.return_value.copy_to.side_effect = lambda path: path.mkdir()
                        snapshot.return_value.content_key.return_value = "7" * 64
                        status = compiler_shards.run_shards(root / "runner", out, jobs=jobs,
                                                            native=True, probe_failure=inject_failure)
                    stderr.flush()
                    report = json.loads((out / "shards.json").read_text(encoding="utf-8"))
                    self.assertEqual(status, int(inject_failure))
                    self.assertEqual(report["pass"], not inject_failure)
                    self.assertEqual([int(task.name) for task in schedule.call_args.args[0]], expected_order)
                    self.assertEqual([row["shard"] for row in report["shards"]], shard_order)
                    self.assertEqual([[line] for line in expected], [row["fixture_rows"] for row in report["shards"]])
                    self.assertTrue(all(row["fixture_costs"] is None for row in report["shards"]))
                    self.assertTrue(all(row["timing_error"] for row in report["shards"] if row["pass"]))
                    self.assertEqual(len(list(out.glob("*/src/_build/source_spans.progress"))), COMPILER_SHARDS)
                    return report, stdout.getvalue().splitlines(), stderr_bytes.getvalue()
                finally:
                    stderr.close()

            for jobs in (1, 20):
                with self.subTest(jobs=jobs):
                    report, lines, error = exercise(jobs)
                    self.assertEqual(report["schedule"]["peak_tasks"], min(jobs, COMPILER_SHARDS))
                    self.assertEqual(lines[:-1], expected)
                    self.assertEqual(error, b"")
                    failed, lines, error = exercise(jobs, inject_failure=True)
                    self.assertEqual([row["shard"] for row in failed["shards"] if not row["pass"]], [2])
                    self.assertEqual(lines, [expected[0], *expected[2:]])
                    self.assertIn(b"COMPILER_CHECK_FAIL case_2-run", error)
            throttled, _, _ = exercise(20, memory=SHARD_MEMORY_MIB)
            self.assertEqual(throttled["schedule"]["peak_tasks"], 1)

            prior = root / "run.prior"
            timed, _, _ = exercise(1, out=prior)
            for row in timed["shards"]:
                row["elapsed_s"] = {COMPILER_SHARDS: 30, 3: 20, 12: 20}.get(row["shard"], 10)
            (prior / "shards.json").write_text(json.dumps(timed), encoding="utf-8")
            longest_first = [COMPILER_SHARDS, 3, 12, *(shard for shard in shard_order
                                                     if shard not in {COMPILER_SHARDS, 3, 12})]
            timed_failure, lines, error = exercise(20, inject_failure=True, memory=2 * SHARD_MEMORY_MIB,
                                                   out=root / "run.timed-failure", expected_order=longest_first)
            self.assertEqual(timed_failure["schedule"]["peak_tasks"], 2)
            self.assertEqual(timed_failure["schedule"]["peak_memory_mib"], 2 * SHARD_MEMORY_MIB)
            self.assertEqual(lines, [expected[0], *expected[2:]])
            self.assertIn(b"COMPILER_CHECK_FAIL case_2-run", error)
            _, lines, error = exercise(2, out=root / "run.timed-success", expected_order=longest_first)
            self.assertEqual(lines[:-1], expected)
            self.assertEqual(error, b"")
            exercise(1, out=root / "run.serial")
            exercise(20, out=root / "run.serial-memory", memory=SHARD_MEMORY_MIB)
            exercise(20, out=root / "run.one-wave")


if __name__ == "__main__":
    unittest.main()
