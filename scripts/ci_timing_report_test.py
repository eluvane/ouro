"""Offline examples of GitHub attempt and local report timing."""
from __future__ import annotations

from copy import deepcopy
import unittest

import ci_timing_report as timing


def at(second):
    return f"2026-01-01T00:00:{second:02}Z"


class TimingReportTest(unittest.TestCase):
    def setUp(self):
        self.identity = {"run_id": 9, "run_attempt": 1, "head_sha": "a" * 40}
        self.run = {"id": 9, "run_attempt": 1, "head_sha": "a" * 40, "created_at": at(0),
                    "run_started_at": at(3), "updated_at": at(58), "status": "completed", "conclusion": "failure"}
        self.rows = [{**self.identity, "id": job_id, "name": name, "created_at": at(created), "started_at": at(started),
                      "completed_at": at(done), "status": "completed", "conclusion": outcome, "steps": []}
                     for job_id, name, created, started, done, outcome in (
                         (10, "Paths", 4, 6, 10, "success"), (11, "Long", 4, 11, 31, "success"),
                         (12, "Queued", 5, 35, 40, "failure"), (13, "Aggregate", 40, 41, 43, "failure"))]
        self.rows[0]["steps"] = [{"name": "Select", "status": "completed", "conclusion": "success",
                                  "started_at": at(6), "completed_at": at(10)}]
        self.pages = [{"total_count": 4, "jobs": self.rows[:2]}, {"total_count": 4, "jobs": self.rows[2:]}]
        self.plan = {**self.identity, "needs": {"10": [], "11": [10], "12": [10], "13": [11, 12]}}

    def test_parallel_jobs_and_steps_are_counted_at_their_own_level(self):
        result = timing.github_timing(self.run, self.pages, self.plan)
        self.assertEqual((result["admission_s"], result["wall_s"], result["runner_minutes"]), (4, 43, round(31 / 60, 6)))
        self.assertEqual(result["critical_path"], {"job_ids": [10, 12, 13], "job_execution_s": 11, "outside_job_execution_s": 32})
        self.assertEqual(result["jobs"][0]["steps"][0]["elapsed_s"], 4)
        self.assertEqual(result["jobs"][2]["wait_s"], 30)
        self.assertEqual(result["conclusion"], "failure")
        self.assertEqual(result["job_conclusions"], {"failure": 2, "success": 2})

    def test_unavailable_evidence_does_not_create_workflow_totals_or_an_inferred_graph(self):
        self.assertIsNone(timing.github_timing(self.run, self.pages)["critical_path"])
        missing_created = deepcopy(self.rows)
        del missing_created[0]["created_at"]
        result = timing.github_timing(self.run, {"total_count": 4, "jobs": missing_created})
        self.assertIsNone(result["admission_s"])
        self.assertIsNone(result["jobs"][0]["wait_s"])
        self.assertEqual(result["wall_s"], 43)
        for data in (self.pages[:1], {"total_count": 0, "jobs": []}):
            with self.subTest(data=data):
                result = timing.github_timing(self.run, data)
                self.assertTrue(all(result[field] is None for field in ("admission_s", "wall_s", "runner_minutes", "critical_path")))
                self.assertTrue(result["diagnostics"])

    def test_a_rerun_uses_the_attempt_start_and_rejects_mixed_inputs(self):
        rerun = {**self.run, "run_attempt": 2}
        page = {"total_count": 4, "jobs": [{**job, "run_attempt": 2} for job in self.rows]}
        result = timing.github_timing(rerun, page)
        self.assertEqual((result["wall_origin"], result["wall_s"], result["admission_s"]), ("run_started_at", 40, None))
        for field, value in (("run_id", 8), ("run_attempt", 2), ("head_sha", "b" * 40)):
            with self.subTest(field=field):
                with self.assertRaisesRegex(ValueError, "differs from the run"):
                    timing.github_timing(self.run, {"total_count": 1, "jobs": [{**self.rows[0], field: value}]})
                with self.assertRaisesRegex(ValueError, "same run_id"):
                    timing.github_timing(self.run, self.pages, {**self.plan, field: value})
        with self.assertRaisesRegex(ValueError, "duplicate job ID"):
            timing.github_timing(self.run, [*self.pages, self.pages[0]])

    def test_invalid_or_incomplete_dependencies_do_not_produce_a_path(self):
        graph = self.plan["needs"]
        for needs, message in (({**graph, "10": [13]}, "cycle"), ({**graph, "10": [99]}, "distinct job IDs")):
            with self.subTest(needs=needs), self.assertRaisesRegex(ValueError, message):
                timing.github_timing(self.run, self.pages, {**self.plan, "needs": needs})
        for needs in ({"10": []}, {**graph, "11": [12]}):
            with self.subTest(needs=needs):
                self.assertIsNone(timing.github_timing(self.run, self.pages, {**self.plan, "needs": needs})["critical_path"])

    def test_equal_completion_seconds_keep_the_terminal_dependency(self):
        self.rows[-1].update(created_at=at(40), started_at=at(40), completed_at=at(40))
        result = timing.github_timing(self.run, self.pages, self.plan)
        self.assertEqual(result["critical_path"]["job_ids"], [10, 12, 13])

    def test_skipped_and_cancelled_jobs_preserve_their_observed_outcome(self):
        page = {"total_count": 1, "jobs": [{**self.rows[0], "conclusion": "skipped", "started_at": None}]}
        skipped = timing.github_timing(self.run, page)
        self.assertEqual(skipped["runner_minutes"], 0)
        self.assertIsNone(skipped["jobs"][0]["wait_s"])
        page["jobs"][0].update(conclusion="cancelled", started_at=at(8))
        cancelled = timing.github_timing({**self.run, "conclusion": "cancelled"}, page)
        self.assertEqual(cancelled["runner_minutes"], round(2 / 60, 6))
        self.assertEqual(cancelled["jobs"][0]["conclusion"], "cancelled")
        page["jobs"][0].update(status="queued", conclusion=None, started_at=at(4), completed_at=None)
        incomplete = timing.github_timing({**self.run, "status": "in_progress", "conclusion": None}, page)
        self.assertIsNone(incomplete["wall_s"])
        self.assertIsNone(incomplete["runner_minutes"])
        self.assertIsNone(incomplete["conclusion"])
        self.assertIsNone(incomplete["jobs"][0]["wait_s"])

    def test_gate_summary_preserves_inclusive_times_and_missing_results(self):
        summary = {"elapsed_s": 12, "pass": False, "preparation": [{"name": "tool", "status": "pass", "elapsed_s": 8}],
                   "gates": [{"name": "scan", "status": "fail", "elapsed_s": 9}], "not_run": ["contracts"]}
        result = timing.gate_timing(summary)
        self.assertEqual(result["elapsed_s"], 12)
        self.assertEqual((result["gates"][0]["elapsed_s"], result["not_run"], result["reported_pass"]), (9, ["contracts"], False))
        native = timing.gate_timing({"gates": [{"name": "x", "status": "pass", "elapsed_ms": 251}]})
        self.assertIsNone(native["elapsed_s"])
        self.assertEqual(native["gates"][0]["elapsed_s"], 0.251)

    def test_quality_log_retains_each_duration_and_raw_exit_code(self):
        old = [b"LINT_SUITE_TIMING lint rc=1 elapsed_s=600\n", b"compiler stderr \xff\n"]
        rows = [*old, b"QUALITY_TIMING suite=lint phase=prepare case=lint-bundle rc=0 elapsed_ms=1200\n",
                b"QUALITY_TIMING suite=analyze-precision phase=run case=reject rc=1 elapsed_ms=45\r\n"]
        self.assertEqual(timing.quality_timings(rows)["measurements"], [
            {"suite": "lint", "phase": "prepare", "case": "lint-bundle", "raw_rc": 0, "elapsed_ms": 1200},
            {"suite": "analyze-precision", "phase": "run", "case": "reject", "raw_rc": 1, "elapsed_ms": 45}])
        empty = timing.quality_timings(old)
        self.assertEqual(empty["measurements"], [])
        self.assertTrue(empty["diagnostics"])
        with self.assertRaisesRegex(ValueError, "line 3: malformed QUALITY_TIMING"):
            timing.quality_timings([*old, b"QUALITY_TIMING suite=lint phase=run\n"])

    def test_bootstrap_uses_phase_windows_and_ignores_archived_command_times(self):
        def phase(name, *intervals, **fields):
            return {"phase": name, "commands": [{"started_s": start, "finished_s": end} for start, end in intervals], **fields}

        report = {"kind": "ouro.current-c-bootstrap.v1", "elapsed_s": 28, "pass": True, "workers": 2,
                  "historical_cache": {"phases": [phase("c0", (0, 100))]},
                  "phases": [phase("c0", cache="hit"), phase("bridge", (1, 4), (2, 5)),
                             phase("p1", (6, 15), (10, 20)), phase("p2", (21, 27))]}
        result = timing.bootstrap_timing(report)
        self.assertEqual((result["observed_prefix_span_s"], result["observed_current_span_s"], result["elapsed_s"]), (4, 21, 28))
        self.assertIsNone(result["phases"][0]["span_s"])
        self.assertEqual(result["phases"][2]["span_s"], 14)
        report["phases"][2]["commands"][0]["finished_s"] = None
        self.assertIsNone(timing.bootstrap_timing(report)["observed_current_span_s"])

    def test_build_timing_retains_cache_outcomes_and_nested_costs(self):
        report = {"kind": "ouro.compiler-build-timing.v1", "status": "failed", "elapsed_s": 30, "build_s": 27,
                  "outer_cache_hit": None, "current": {"cache": "miss", "reason": "inputs changed", "stage_span_s": 22},
                  "historical": {"cache": "hit", "restored_bytes": 100, "verification_s": 2, "stage_span_s": None}}
        result = timing.bootstrap_timing(report)
        self.assertEqual((result["elapsed_s"], result["build_s"], result["status"]), (30, 27, "failed"))
        self.assertEqual((result["current"]["reason"], result["current"]["stage_span_s"]), ("inputs changed", 22))
        self.assertEqual((result["historical"]["restored_bytes"], result["historical"]["verification_s"]), (100, 2))
        self.assertIsNone(result["outer_cache_hit"])
        self.assertIsNone(result["historical"]["stage_span_s"])


if __name__ == "__main__":
    unittest.main()
