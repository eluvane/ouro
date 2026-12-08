"""Offline examples of GitHub attempt and local report timing."""
from __future__ import annotations

import base64
from contextlib import redirect_stdout
from copy import deepcopy
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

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

    def comparison_run(self, run_id, finish, cache, attempt=1, *, event="workflow_dispatch", gate_report=None):
        run = {**self.run, "id": run_id, "run_attempt": attempt, "repository": {"id": 80}, "workflow_id": 12,
               "event": event, "conclusion": "success"}
        jobs = [{**job, "run_id": run_id, "run_attempt": attempt, "conclusion": "success"} for job in self.rows]
        jobs[-1]["completed_at"] = at(finish)
        result = timing.github_timing(run, {"total_count": len(jobs), "jobs": jobs}, gate_report=gate_report)
        result["supplied_labels"] = {"change_class": "compiler", "cache_state": cache}
        return result

    def test_comparison_uses_whole_attempts_and_reports_signed_deltas(self):
        before = self.comparison_run(20, 43, "cold")
        after = self.comparison_run(21, 42, "warm")
        comparison = timing.compare_runs(before, after)
        self.assertEqual((comparison["before"]["run_id"], comparison["after"]["cache_state"]), (20, "warm"))
        self.assertEqual(comparison["after_minus_before"], {"wall_s": -1, "admission_s": 0, "runner_minutes": -0.016667})
        retry = timing.compare_runs(before, self.comparison_run(20, 42, "warm", attempt=2))
        self.assertEqual(retry["after_minus_before"], {"wall_s": None, "admission_s": None, "runner_minutes": -0.016667})
        self.assertTrue(retry["diagnostics"])

    def test_comparison_checks_workflow_outcome_class_and_cache_context(self):
        before = self.comparison_run(20, 43, "cold")
        after = self.comparison_run(21, 42, "warm")
        for field, value, reason in (("workflow_id", 13, "workflow_id"), ("event", "push", "event"),
                                     ("conclusion", "failure", "conclusion"), ("head_sha", "b" * 40, "cross-cache"),
                                     ("total_count", 8, "complete job inventories"), ("run_id", 20, "distinct")):
            with self.subTest(field=field), self.assertRaisesRegex(ValueError, reason):
                timing.compare_runs(before, {**after, field: value})
        with self.assertRaisesRegex(ValueError, "change_class"):
            timing.compare_runs(before, {**after, "supplied_labels": {"change_class": "docs", "cache_state": "warm"}})
        with self.assertRaisesRegex(ValueError, "known cache state"):
            timing.compare_runs(before, {**after, "supplied_labels": {"change_class": "compiler", "cache_state": "unknown"}})
        after["jobs"][0]["name"] = "Other job"
        with self.assertRaisesRegex(ValueError, "cross-cache"):
            timing.compare_runs(before, after)
        after["supplied_labels"]["cache_state"] = "cold"
        self.assertIn("job names or outcomes differ", timing.compare_runs(before, after)["diagnostics"][0])

    def test_pr_cache_comparison_requires_the_tested_merge_and_plan_from_each_attempt(self):
        source = self.identity["head_sha"]
        merge = "b" * 40
        gate = {"kind": "ouro.ci-gate-report.v1", "job_id": "fast-host", "tested_sha": merge, "plan_digest": "d" * 64,
                "build_identity": {"run_id": "20", "run_attempt": "1", "compiler_sha256": None}}
        other_gate = {**gate, "build_identity": {**gate["build_identity"], "run_id": "21"}}
        before = self.comparison_run(20, 43, "cold", event="pull_request", gate_report=gate)
        after = self.comparison_run(21, 42, "warm", event="pull_request", gate_report=other_gate)
        result = timing.compare_runs(before, after)
        self.assertEqual((result["before"]["head_sha"], result["before"]["tested_sha"], result["after_minus_before"]["wall_s"]), (source, merge, -1))
        missing = {**after, "gate_report_identity": None, "tested_sha": merge}
        with self.assertRaisesRegex(ValueError, "requires --gate-report"):
            timing.compare_runs(before, missing)
        for field, value, reason in (("tested_sha", "c" * 40, "tested checkout SHAs"), ("plan_digest", "e" * 64, "plan digests")):
            with self.subTest(field=field), self.assertRaisesRegex(ValueError, reason):
                timing.compare_runs(before, {**after, "gate_report_identity": {**other_gate, field: value}})
        same_cache = {**after, "supplied_labels": before["supplied_labels"], "gate_report_identity": {**other_gate, "tested_sha": "c" * 40}}
        self.assertIn("The tested checkout SHAs differ.", timing.compare_runs(before, same_cache)["diagnostics"])
        self.assertIsNone(timing.compare_runs(before, {**same_cache, "gate_report_identity": None})["after"]["tested_sha"])
        with self.assertRaisesRegex(ValueError, "build_identity differs"):
            timing.compare_runs(before, {**after, "gate_report_identity": gate})
        for bad, reason in ((gate, "build_identity differs"), ({**other_gate, "plan_digest": None}, "plan_digest"),
                            ({**other_gate, "build_identity": {"run_id": "21", "run_attempt": "2"}}, "build_identity differs")):
            with self.subTest(gate=bad), self.assertRaisesRegex(ValueError, reason):
                self.comparison_run(21, 42, "warm", event="pull_request", gate_report=bad)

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

    def test_queued_placeholders_do_not_hide_the_first_runner_start(self):
        created = "2026-12-05T05:58:52Z"
        run = {**self.run, "created_at": created, "run_started_at": created, "updated_at": "2026-12-05T06:11:24Z",
               "status": "in_progress", "conclusion": None}
        queued = {**self.identity, "id": 145569368359, "name": "Queued compiler", "status": "queued", "conclusion": None,
                  "created_at": created, "started_at": created, "completed_at": None, "steps": [],
                  "runner_id": 0, "runner_name": "", "runner_group_id": 0}
        assigned = {**queued, "id": 145569368373, "name": "Assigned compiler", "status": "in_progress",
                    "started_at": "2026-12-05T06:11:21Z", "runner_id": 1000024051,
                    "runner_name": "runner", "runner_group_id": 1}
        other_queued = {**queued, "id": 145569368394, "name": "Other queued compiler"}
        result = timing.github_timing(run, {"total_count": 3, "jobs": [queued, assigned, other_queued]})
        first, active, last = result["jobs"]
        for job in (first, last):
            for field in ("started_at", "time_to_start_s", "wait_s", "elapsed_s"):
                self.assertIsNone(job[field])
        self.assertEqual((active["wait_s"], active["time_to_start_s"], result["time_to_first_start_s"]), (749, 749, 749))
        self.assertIsNone(result["wall_s"])
        self.assertIsNone(result["runner_minutes"])
        queued_only = timing.github_timing(run, {"total_count": 2, "jobs": [queued, other_queued]})
        self.assertIsNone(queued_only["time_to_first_start_s"])

        missing = {**self.rows[2], "created_at": created, "status": "in_progress",
                   "conclusion": None, "started_at": None, "completed_at": None}
        incomplete = timing.github_timing(run, {"total_count": 2, "jobs": [assigned, missing]})
        self.assertIsNone(incomplete["time_to_first_start_s"])

    def test_cancelled_before_assignment_counts_wait_until_completion(self):
        stopped = {**self.rows[1], "conclusion": "cancelled", "completed_at": at(43),
                   "runner_id": 0, "runner_name": "", "runner_group_id": 0, "steps": []}
        needs = {**self.identity, "needs": {"10": [], "11": [10]}}
        for name, started in (("Portable (macos-latest)", at(4)), ("Kernel", None)):
            with self.subTest(name=name, started=started):
                row = {**stopped, "name": name, "started_at": started}
                result = timing.github_timing(self.run, {"total_count": 2, "jobs": [self.rows[0], row]}, needs)
                job = result["jobs"][1]
                self.assertEqual((job["conclusion"], job["elapsed_s"], job["wait_s"]), ("cancelled", 0, 39))
                self.assertIsNone(job["started_at"])
                self.assertIsNone(job["time_to_start_s"])
                self.assertEqual((result["wall_s"], result["time_to_first_start_s"], result["runner_minutes"]),
                                 (43, 6, round(4 / 60, 6)))
                self.assertEqual(result["job_conclusions"], {"cancelled": 1, "success": 1})
                self.assertEqual(result["critical_path"],
                                 {"job_ids": [10, 11], "job_execution_s": 4, "outside_job_execution_s": 39})
                measures, _ = timing.comparison_metrics(result, [])
                self.assertEqual(measures["job", name, "Creation to cancellation", "s"], 39)
                if name == "Kernel":
                    self.assertEqual(measures["workflow", "", "Kernel creation to cancellation", "s"], 39)

        stopped["started_at"] = stopped["created_at"]
        result = timing.github_timing(self.run, {"total_count": 1, "jobs": [stopped]})
        self.assertEqual((result["wall_s"], result["runner_minutes"]), (43, 0))
        self.assertIsNone(result["time_to_first_start_s"])

    def test_cancelled_jobs_with_work_or_incomplete_runner_metadata_keep_reported_times(self):
        stopped = {**self.rows[1], "conclusion": "cancelled", "started_at": at(4), "completed_at": at(43),
                   "runner_id": 0, "runner_name": "", "runner_group_id": 0, "steps": []}
        for changes in ({"runner_id": 23, "runner_name": "runner", "runner_group_id": 1},
                        {"steps": self.rows[0]["steps"]}, {"runner_id": None}, {"steps": None}):
            with self.subTest(changes=changes):
                result = timing.github_timing(self.run, {"total_count": 1, "jobs": [{**stopped, **changes}]})
                job = result["jobs"][0]
                self.assertEqual((job["conclusion"], job["wait_s"], job["elapsed_s"]), ("cancelled", 0, 39))
                self.assertEqual((result["time_to_first_start_s"], result["runner_minutes"]), (4, 0.65))

        del stopped["runner_id"], stopped["started_at"]
        result = timing.github_timing(self.run, {"total_count": 1, "jobs": [stopped]})
        job = result["jobs"][0]
        self.assertIsNone(job["wait_s"])
        self.assertIsNone(job["elapsed_s"])
        self.assertIsNone(result["time_to_first_start_s"])
        self.assertIsNone(result["runner_minutes"])
        self.assertEqual(result["wall_s"], 43)

    def test_gate_summary_preserves_inclusive_times_and_missing_results(self):
        summary = {"elapsed_s": 12, "pass": False, "preparation": [{"name": "tool", "status": "pass", "elapsed_s": 8}],
                   "run_id": "9", "scheduler": {"peak_jobs": 2}, "build_identity": {"compiler_sha256": "a" * 64},
                   "gates": [{"name": "scan", "status": "fail", "elapsed_s": 9, "jobs": 2, "memory_mib": 4096,
                              "sampled_peak_rss_mib": 128.5}], "not_run": ["contracts"]}
        result = timing.gate_timing(summary)
        self.assertEqual(result["elapsed_s"], 12)
        self.assertEqual(result["gates"], summary["gates"])
        for field in ("run_id", "scheduler", "build_identity"):
            self.assertEqual(result[field], summary[field])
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
        self.assertEqual(result["exclusive_phases_s"], {"historical_stage_window": 4, "current_stage_window": 21, "unattributed_bootstrap": 3})
        self.assertIsNone(result["phases"][0]["span_s"])
        self.assertEqual(result["phases"][2]["span_s"], 14)
        report["phases"][-1]["discarded_commands"] = [{"started_s": 25, "finished_s": 28}]
        self.assertEqual(timing.bootstrap_timing(report)["exclusive_phases_s"]["current_stage_window"], 22)
        with self.assertRaisesRegex(ValueError, "windows overlap"):
            timing.bootstrap_timing({**report, "phases": [phase("bridge", (1, 8)), phase("p1", (7, 9))]})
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

    def test_compiler_phases_partition_observed_wall_time_on_build_and_cache_hit(self):
        report = {"kind": "ouro.compiler-build-timing.v1", "elapsed_s": 30, "build_s": 25,
                  "current": {"verification_s": 4, "stage_span_s": 12}, "historical": {"verification_s": 1, "stage_span_s": 8}}
        self.assertEqual(timing.bootstrap_timing(report)["exclusive_phases_s"],
                         {"current_verification": 4, "historical_verification": 1, "historical_stage_window": 8,
                          "current_stage_window": 12, "unattributed_bootstrap": 4, "unattributed_outside_bootstrap": 1})
        report.update(elapsed_s=5, build_s=0, current={"cache": "hit", "verification_s": 4, "stage_span_s": 0},
                      historical={"cache": "not_checked", "verification_s": 0, "stage_span_s": None})
        phases = timing.bootstrap_timing(report)["exclusive_phases_s"]
        self.assertEqual((phases["historical_stage_window"], phases["unattributed_bootstrap"], phases["unattributed_outside_bootstrap"]), (None, 0, 1))
        self.assertIsNone(timing.bootstrap_timing({**report, "build_s": None})["exclusive_phases_s"])
        with self.assertRaisesRegex(ValueError, "exceed their containing"):
            timing.bootstrap_timing({**report, "elapsed_s": 3})

    def observer_inputs(self):
        source = ("name: CI\njobs:\n  route:\n    name: Paths\n  suites:\n    name: PR (${{ matrix.group }})\n"
                  "    needs: route\n    strategy:\n      matrix:\n        group: [long, queued]\n  aggregate:\n    name: Kernel\n    needs: [route, suites]\n")
        inputs = {}
        for number, sha in ((21, "b" * 40), (20, "a" * 40)):
            repo = {"id": 80, "full_name": "example/ouro"}
            run = {**self.run, "id": number, "head_sha": sha, "repository": repo, "head_repository": repo, "workflow_id": 12,
                   "event": "push", "path": timing.CI_WORKFLOW, "head_branch": "main", "conclusion": "success"}
            labels = ["Paths", "PR (long)", "PR (queued)", "Kernel"]
            jobs = [{**row, "run_id": number, "head_sha": sha, "name": name, "conclusion": "success", "labels": ["ubuntu-latest"]}
                    for row, name in zip(self.rows, labels, strict=True)]
            if number == 20:
                jobs[2].update(started_at=at(20), completed_at=at(25))
                jobs[3].update(created_at=at(31), started_at=at(32), completed_at=at(33))
            inputs[number] = {"run": run, "jobs": {"total_count": 4, "jobs": jobs}, "workflow": source}
        return inputs

    def observed_markdown(self, inputs):
        repo = "example/ouro"
        calls = []

        def query(path, *fields, pages=False):
            calls.append(path)
            if path.endswith("actions/workflows/ouro-pr.yml/runs"):
                self.assertEqual(fields, ("event=push", "branch=main", "status=completed", "per_page=2"))
                return {"total_count": len(inputs), "workflow_runs": [item["run"] for item in inputs.values()]}
            if path.endswith("/jobs"):
                self.assertTrue(pages)
                self.assertEqual(fields, ("per_page=100",))
                number = int(path.split("/")[-4])
                self.assertEqual(path, f"repos/{repo}/actions/runs/{number}/attempts/1/jobs")
                return [inputs[number]["jobs"]]
            self.assertEqual(path, f"repos/{repo}/contents/{timing.CI_WORKFLOW}")
            (source,) = [item["workflow"] for item in inputs.values() if fields == (f"ref={item['run']['head_sha']}",)]
            if source is None:
                raise ValueError("workflow source unavailable")
            return {"type": "file", "path": timing.CI_WORKFLOW, "encoding": "base64", "size": len(source.encode()),
                    "content": base64.b64encode(source.encode()).decode()}

        result = "\n".join(timing.observe_ci(query, repo, "main", "https://github.test"))
        self.assertLessEqual(len(calls), 5)
        return result

    def test_scheduled_summary_uses_the_exact_workflow_and_observed_job_intervals(self):
        report = self.observed_markdown(self.observer_inputs())
        self.assertIn("<code>Paths</code> → <code>PR (queued)</code> → <code>Kernel</code>", report)
        self.assertIn("| Wall (s) | 43.00 | 33.00 | +10.00 |", report)
        self.assertIn("| Admission (s) | 4.00 | 4.00 | +0.00 |", report)
        self.assertIn("increase in job wait was +15.00 s for <code>PR (queued)</code>", report)
        self.assertIn("runner image can vary", report)
        self.assertIn("/actions/runs/21/attempts/1", report)

    def test_scheduled_summary_matches_portable_runner_names_from_the_workflow(self):
        source = (Path(__file__).resolve().parents[1] / timing.CI_WORKFLOW).read_text(encoding="utf-8-sig")
        for runner in ("macos-latest", "macos-26-intel"):
            with self.subTest(runner=runner):
                inputs = self.observer_inputs()
                for attempt in inputs.values():
                    paths, _, portable, report = attempt["jobs"]["jobs"]
                    portable.update(name=f"Portable ({runner})", labels=[runner], conclusion="cancelled")
                    report.update(name="Report Portable cancellation", conclusion="failure")
                    attempt.update(workflow=source, jobs={"total_count": 3, "jobs": [paths, portable, report]})
                    attempt["run"]["conclusion"] = "failure"
                self.assertIn(f"<code>Paths</code> → <code>Portable ({runner})</code> → <code>Report Portable cancellation</code>",
                              self.observed_markdown(inputs))

    def test_needs_output_job_names_are_literal_unambiguous_and_single(self):
        expression = "${{ needs.paths.outputs.portable_runner }}"
        source = ("name: CI\njobs:\n  paths:\n    name: Paths\n  portable-kernel-smoke:\n"
                  "    name: Portable [sdk].+ (" + expression + ")\n    needs: paths\n")
        paths = {"id": 10, "name": "Paths", "conclusion": "success"}
        portable = {"id": 12, "name": "Portable [sdk].+ (macos-latest)", "conclusion": "success"}
        skipped = {**portable, "name": "portable-kernel-smoke", "conclusion": "skipped"}
        self.assertEqual(timing.workflow_job_graph(source, [paths, portable]), {"10": [], "12": [10]})
        self.assertEqual(timing.workflow_job_graph(source, [paths, skipped]), {"10": [], "12": [10]})
        for name in ("Portable sZZ (macos-latest)", "Portable [sdk].+ ()", "Portable [sdk].+ (macos intel)",
                     "portable-kernel-smoke"):
            with self.subTest(name=name), self.assertRaisesRegex(ValueError, "no unique workflow job"):
                timing.workflow_job_graph(source, [paths, {**portable, "name": name}])
        with self.assertRaisesRegex(ValueError, "no unique workflow job"):
            other = source + "  other:\n    name: Portable [sdk].+ (macos-latest)\n"
            timing.workflow_job_graph(other, [paths, portable])
        with self.assertRaisesRegex(ValueError, "multiple observed jobs for workflow job portable-kernel-smoke"):
            timing.workflow_job_graph(source, [paths, portable, {**skipped, "id": 13}])
        with self.assertRaisesRegex(ValueError, "a dependency of portable-kernel-smoke is absent"):
            timing.workflow_job_graph(source, [skipped])
        for unsupported in (expression + expression, expression + "${{ matrix.group }}",
                            "${{ needs.other.outputs.portable_runner }}", "${{ needs.paths.outputs['portable_runner'] }}"):
            with self.subTest(unsupported=unsupported), self.assertRaisesRegex(ValueError, "unsupported job name expression"):
                timing.workflow_job_graph(source.replace(expression, unsupported), [paths, portable])
        with self.assertRaisesRegex(ValueError, "unsupported job name expression"):
            timing.workflow_job_graph(source.replace("Portable [sdk].+ (" + expression + ")", expression), [paths, portable])

    def test_scheduled_summary_keeps_latest_facts_when_history_or_graph_is_incompatible(self):
        for issue, reason in (("labels", "runner labels differ"), ("absent labels", "Runner labels are unavailable"),
                              ("definition", "workflow definitions differ"),
                              ("partial", "job inventory is incomplete"), ("cancelled", "did not complete successfully"),
                              ("missing", "No earlier completed")):
            with self.subTest(issue=issue):
                inputs = self.observer_inputs()
                if issue == "labels":
                    inputs[20]["jobs"]["jobs"][2]["labels"] = ["macos-latest"]
                elif issue == "absent labels":
                    for attempt in inputs.values():
                        del attempt["jobs"]["jobs"][2]["labels"]
                elif issue == "definition":
                    inputs[20]["workflow"] += "\n# Previous workflow.\n"
                elif issue == "partial":
                    inputs[20]["jobs"]["total_count"] += 1
                elif issue == "cancelled":
                    inputs[20]["run"]["conclusion"] = "cancelled"
                else:
                    del inputs[20]
                report = self.observed_markdown(inputs)
                self.assertIn("| Wall (s) | 43.00 |", report)
                self.assertIn("Comparison unavailable", report)
                self.assertIn(reason, report)
                self.assertNotIn("| Change |", report)
        inputs = self.observer_inputs()
        inputs[21]["workflow"] = None
        report = self.observed_markdown(inputs)
        self.assertIn("Critical path unavailable", report)
        self.assertIn("longest observed job wait was 30.00 s", report)
        inputs = self.observer_inputs()
        inputs[21]["workflow"] += "  other:\n    name: PR (${{ matrix.group }})\n    needs: route\n"
        self.assertIn("no unique workflow job", self.observed_markdown(inputs))
        self.assertIn("No completed CI push", self.observed_markdown({}))

    def test_observer_uses_read_only_metadata_and_retains_an_advisory_on_api_failure(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "step-summary.md"
            env = {"DEFAULT_BRANCH": "main", "GITHUB_REF": "refs/heads/main", "GITHUB_EVENT_NAME": "schedule",
                   "GITHUB_REPOSITORY": "example/ouro", "GITHUB_SERVER_URL": "https://github.test", "GITHUB_STEP_SUMMARY": str(target)}
            with patch.dict(os.environ, env, clear=True), patch("ci_full_health.api", side_effect=ValueError("HTTP 403")) as query, redirect_stdout(io.StringIO()):
                self.assertEqual(timing.main(["--observe-ci"]), 0)
            query.assert_called_once_with("repos/example/ouro/actions/workflows/ouro-pr.yml/runs", "event=push", "branch=main",
                                          "status=completed", "per_page=2", timeout=6)
            self.assertIn("CI timing unavailable", target.read_text(encoding="utf-8"))
            self.assertIn("HTTP 403", target.read_text(encoding="utf-8"))


class ParentComparisonTest(unittest.TestCase):
    def setUp(self):
        self.base_sha, self.candidate_sha = "a" * 40, "b" * 40
        self.commit = {"sha": self.candidate_sha, "parents": [{"sha": "c" * 40}, {"sha": self.base_sha}]}

    def inputs(self, *, baseline=False):
        run_id, head, tested, done = (25, "d" * 40, self.base_sha, 40) if baseline else (27, "e" * 40, self.candidate_sha, 35)
        run = {"id": run_id, "run_attempt": 1, "head_sha": head, "repository": {"id": 3}, "workflow_id": 4,
               "event": "pull_request", "status": "completed", "conclusion": "success", "created_at": at(0)}
        jobs = [{"id": idx, "run_id": run_id, "run_attempt": 1, "head_sha": head, "name": job, "status": "completed",
                 "conclusion": "success", "labels": [label], "created_at": at(2), "started_at": at(start), "completed_at": at(end),
                 "steps": []} for idx, (job, label, start, end) in enumerate((
                     ("Checks", "ubuntu-latest", 5, 30), ("Windows", "windows-latest", 5, 28),
                     ("Kernel", "ubuntu-latest", 32, done), ("Postrun", "ubuntu-latest", 41, 49)), 10)]
        jobs[0]["steps"] = [{"name": "Run checks", "status": "completed", "conclusion": "success",
                             "started_at": at(5), "completed_at": at(30 if baseline else 25)}]
        plan = {"profile": "targeted", "tested_sha": tested, "pr_head_sha": head, "selected_gate_ids": ["scan", "check"],
                "selected_fixture_ids": ["import-ok"], "jobs": {"checks": {"gate_ids": ["scan", "check"]},
                                                               "windows-validation": {"gate_ids": []}}}
        gate = {"kind": "ouro.ci-gate-report.v1", "pass": True, "tested_sha": tested, "job_id": "checks",
                "plan_digest": timing.hash_json(plan), "build_identity": {"run_id": str(run_id), "run_attempt": "1"},
                "gates": [{"name": name, "status": "pass", "elapsed_s": 19 if baseline else 16} for name in ("scan", "check")]}
        return run, {"total_count": len(jobs), "jobs": jobs}, plan, gate

    def sample(self, *, baseline=False, edit=None):
        run, jobs, plan, receipt = self.inputs(baseline=baseline)
        if edit:
            edit(run, jobs, plan, receipt)
        receipt["plan_digest"] = timing.hash_json(plan)
        result = timing.github_timing(run, jobs, ci_plan=plan, gate_reports=[receipt])
        result["supplied_labels"] = {"cache_state": "warm"}
        return result

    def split_sample(self, **job_fields):
        run, page, plan, receipt = self.inputs()
        plan["jobs"]["checks"] = {"gate_ids": ["scan"]}
        plan["jobs"]["second-checks"] = {"gate_ids": ["check"]}
        plan["jobs"]["prepare-smith"] = {"gate_ids": []}
        receipt["gates"].pop()
        receipt["plan_digest"] = timing.hash_json(plan)
        moved = {**receipt, "job_id": "second-checks",
                 "gates": [{"name": "check", "status": "pass", "elapsed_s": 12}]}
        page["jobs"].append({**page["jobs"][0], "id": 100, "name": "PR (second-checks)", **job_fields})
        page["total_count"] += 1
        result = timing.github_timing(run, page, ci_plan=plan, gate_reports=[receipt, moved])
        result["supplied_labels"] = {"cache_state": "warm"}
        return result

    def test_comparison_keeps_kernel_latency_runner_usage_and_work_on_separate_clocks(self):
        result = timing.compare_timing(self.sample(baseline=True), self.sample(), self.commit)
        self.assertEqual((result["comparable"], result["parent_index"], result["diagnostics"]), (True, 2, []))
        self.assertNotEqual(result["candidate"]["head_sha"], result["candidate"]["tested_sha"])
        metrics = {(row["section"], row["job"], row["measure"]): row for row in result["metrics"]}
        def values(key):
            return tuple(metrics[key][side] for side in ("baseline", "candidate", "delta"))
        self.assertEqual(values(("workflow", "", "Time to Kernel completion")), (40, 35, -5))
        self.assertEqual(values(("workflow", "", "Time to Kernel start")), (32, 32, 0))
        self.assertEqual(values(("workflow", "", "Kernel creation to start")), (30, 30, 0))
        self.assertEqual(values(("workflow", "", "Time to first job start")), (5, 5, 0))
        self.assertEqual(values(("workflow", "", "Time to last job completion")), (49, 49, 0))
        self.assertEqual(values(("job", "Checks", "Execution")), (25, 25, 0))
        self.assertEqual(values(("step", "Checks", "Run checks")), (25, 20, -5))
        self.assertEqual(values(("gates", "", "scan")), (19, 16, -3))

    def test_git_commit_to_kernel_uses_only_a_timestamp_for_the_tested_commit(self):
        run, jobs, plan, receipt = self.inputs()
        commit = {"id": run["head_sha"], "timestamp": "2025-12-31T23:59:50Z"}
        push = {**run, "event": "push", "head_commit": commit}
        observed = timing.github_timing(push, jobs)
        self.assertEqual((observed["kernel"]["git_commit_to_completion_s"], observed["kernel"]["wall_s"]), (45, 35))
        merged = timing.github_timing({**run, "head_commit": commit}, jobs, ci_plan=plan, gate_reports=[receipt])
        self.assertEqual(merged["context"]["tested_sha"], self.candidate_sha)
        self.assertIsNone(merged["kernel"]["git_commit_to_completion_s"])
        result = timing.compare_timing(observed, merged)
        row = next(row for row in result["metrics"] if row["measure"] == "Git commit timestamp to Kernel completion")
        self.assertEqual((row["baseline"], row["candidate"]), (45, None))
        for stamp in (None, "invalid", at(36)):
            with self.subTest(timestamp=stamp):
                data = timing.github_timing({**push, "head_commit": {**commit, "timestamp": stamp}}, jobs)
                self.assertIsNone(data["kernel"]["git_commit_to_completion_s"])
        jobs["jobs"][2].update(status="in_progress", conclusion=None, completed_at=None)
        self.assertIsNone(timing.github_timing(push, jobs)["kernel"]["git_commit_to_completion_s"])

    def test_missing_or_mismatched_identity_withholds_deltas_but_retains_observations(self):
        baseline = self.sample(baseline=True)
        for field, value in (("repository_id", 1), ("event", "push"), ("profile", "fast"), ("workload_sha256", None),
                             ("workflow_id", None)):
            with self.subTest(field=field):
                candidate = self.sample()
                candidate["context"][field] = value
                result = timing.compare_timing(baseline, candidate, self.commit)
                self.assertFalse(result["comparable"])
                self.assertTrue(any(field in note for note in result["diagnostics"]))
                self.assertTrue(all(row["delta"] is None for row in result["metrics"]))
                self.assertTrue(any(row["baseline"] and row["candidate"] for row in result["metrics"]))
        for state in ("cold", "mixed", "unknown", None):
            candidate = self.sample()
            candidate["supplied_labels"]["cache_state"] = state
            self.assertFalse(timing.compare_timing(baseline, candidate, self.commit)["comparable"])
        for commit in (None, {"sha": self.candidate_sha, "parents": [{"sha": "d" * 40}]}):
            result = timing.compare_timing(baseline, self.sample(), commit)
            self.assertFalse(result["comparable"])
            self.assertIsNone(result["parent_index"])
        with self.assertRaisesRegex(ValueError, "tested candidate SHA"):
            timing.compare_timing(baseline, self.sample(), {**self.commit, "sha": "e" * 40})

    def test_runner_classes_follow_jobs_when_the_same_two_hosts_swap_work(self):
        baseline = self.sample(baseline=True)
        candidate = self.sample()
        left, right = candidate["jobs"][:2]
        left["runner_labels"], right["runner_labels"] = right["runner_labels"], left["runner_labels"]
        result = timing.compare_timing(baseline, candidate, self.commit)
        self.assertFalse(result["comparable"])
        self.assertTrue(any("runner labels" in note and "Checks" in note for note in result["diagnostics"]))
        del right["runner_labels"]
        self.assertFalse(timing.compare_timing(baseline, candidate, self.commit)["comparable"])
        candidate = self.sample()
        candidate["jobs"][0]["runner_group_id"] = 4
        result = timing.compare_timing(baseline, candidate, self.commit)
        self.assertFalse(result["comparable"])
        self.assertTrue(any("runner group" in note and "Checks" in note for note in result["diagnostics"]))

    def test_workload_covers_external_jobs_and_allows_equivalent_worker_splits(self):
        def special(_run, _jobs, plan, _receipt):
            plan["jobs"]["editor"] = {"gate_ids": []}

        baseline = self.sample(baseline=True)
        result = timing.compare_timing(baseline, self.sample(edit=special), self.commit)
        self.assertFalse(result["comparable"])
        self.assertIn("The attempts have different workload_sha256.", result["diagnostics"])
        split_result = timing.compare_timing(baseline, self.split_sample(), self.commit)
        self.assertTrue(split_result["comparable"])
        self.assertIn("'PR (second-checks)' ran in only one attempt.", split_result["detail_diagnostics"])
        moved = next(row for row in split_result["metrics"] if row["section"] == "gates" and row["measure"] == "check")
        self.assertEqual((moved["baseline_job"], moved["candidate_job"], moved["delta"]), ("checks", "second-checks", -7))

    def test_gate_move_requires_equivalent_runner_evidence(self):
        for fields, expected_delta in (
            ({"runner_group_id": 4}, -7),
            ({"runner_group_id": 4, "labels": ["windows-latest"]}, None),
            ({"runner_group_id": 5}, None),
            ({}, None),
            ({"runner_group_id": 4, "name": "Unidentified job"}, None),
        ):
            with self.subTest(fields=fields):
                baseline = self.sample(baseline=True)
                candidate = self.split_sample(**fields)
                baseline["jobs"][0]["runner_group_id"] = candidate["jobs"][0]["runner_group_id"] = 4
                result = timing.compare_timing(baseline, candidate, self.commit)
                self.assertTrue(result["comparable"])
                metrics = {(row["section"], row["measure"]): row for row in result["metrics"]}
                moved = metrics["gates", "check"]
                self.assertEqual((moved["baseline"], moved["candidate"], moved["delta"]), (19, 12, expected_delta))
                self.assertEqual(metrics["gates", "scan"]["delta"], -3)
                self.assertEqual(metrics["workflow", "Time to Kernel completion"]["delta"], -5)
                if expected_delta is None:
                    self.assertTrue(any("Gate 'check'" in note for note in result["detail_diagnostics"]))

    def test_anvil_gate_runner_accepts_current_and_historical_job_names(self):
        for owner, names in (("smith", ("Prepared Anvil", "Prepared Smith")),
                             ("smith-nightly", ("Nightly Anvil", "Nightly Smith"))):
            for name in names:
                for label in (name, f"{name} ({owner})"):
                    with self.subTest(label=label):
                        sample = {"runner_classes": {label: ("ubuntu-latest",)}, "runner_group_ids": {label: 4}}
                        self.assertEqual(timing.gate_runner(sample, owner), (("ubuntu-latest",), 4))

    def test_plan_and_gate_identity_cannot_cross_attempts_or_substitute_the_pr_head(self):
        run, jobs, plan, receipt = self.inputs()
        unbound = timing.github_timing(run, jobs, ci_plan=plan)
        self.assertIsNone(unbound["context"]["tested_sha"])
        self.assertIsNone(unbound["context"]["workload_sha256"])
        numeric = timing.github_timing(run, jobs, ci_plan=plan, gate_reports=[
            {**receipt, "build_identity": {"run_id": run["id"], "run_attempt": run["run_attempt"]}},
        ])
        self.assertEqual(numeric["gate_report_identity"]["build_identity"], receipt["build_identity"])
        for changes in ({"plan_digest": "f" * 64}, {"tested_sha": run["head_sha"]},
                        {"build_identity": {"run_id": "26", "run_attempt": "1"}},
                        {"build_identity": {"run_id": "27", "run_attempt": "2"}}):
            with self.subTest(changes=changes), self.assertRaisesRegex(ValueError, "differs from the run"):
                timing.github_timing(run, jobs, ci_plan=plan, gate_reports=[{**receipt, **changes}])
        with self.assertRaisesRegex(ValueError, "Actions head SHA"):
            timing.github_timing(run, jobs, ci_plan={**plan, "pr_head_sha": self.base_sha}, gate_reports=[receipt])
        candidate = self.sample()
        candidate["kernel"] = None
        result = timing.compare_timing(self.sample(baseline=True), candidate, self.commit)
        self.assertFalse(result["comparable"])
        self.assertTrue(any("Kernel" in note for note in result["diagnostics"]))

    def test_older_saved_reports_recover_kernel_and_job_start_from_timestamps(self):
        older = json.loads(json.dumps(self.sample(baseline=True), default=timing.datetime.isoformat))
        for field in ("kernel", "context", "time_to_first_start_s", "gate_reports"):
            del older[field]
        for job in older["jobs"]:
            del job["runner_labels"], job["time_to_start_s"]
        result = timing.compare_timing(older, self.sample(), self.commit)
        values = {row["measure"]: row["baseline"] for row in result["metrics"] if row["section"] == "workflow"}
        self.assertEqual((values["Time to Kernel completion"], values["Time to Kernel start"], values["Time to first job start"]),
                         (40, 32, 5))
        self.assertFalse(result["comparable"])
        self.assertTrue(all(row["delta"] is None for row in result["metrics"]))

    def test_scoped_analyzer_arguments_are_part_of_the_workload(self):
        def scope(family, core):
            def edit(_run, _jobs, plan, receipt):
                gate = "analyze-precision-affected"
                plan["selected_gate_ids"].append(gate)
                plan["jobs"]["checks"]["gate_ids"].append(gate)
                plan.update(analyzer_families=[family], analyzer_cores=[core])
                receipt["gates"].append({"name": gate, "status": "pass", "elapsed_s": 1})
            return edit

        baseline = self.sample(baseline=True, edit=scope("core", "budget"))
        same = self.sample(edit=scope("core", "budget"))
        self.assertTrue(timing.compare_timing(baseline, same, self.commit)["comparable"])
        for family, core in (("types", "budget"), ("core", "infer")):
            candidate = self.sample(edit=scope(family, core))
            with self.subTest(family=family, core=core):
                result = timing.compare_timing(baseline, candidate, self.commit)
                self.assertFalse(result["comparable"])
                self.assertIn("The attempts have different workload_sha256.", result["diagnostics"])

    def test_cli_round_trip_emits_json_and_github_markdown_for_saved_attempts(self):
        with tempfile.TemporaryDirectory() as temp:
            directory = Path(temp)
            def save(name, data):
                path = directory / name
                path.write_text(json.dumps(data), encoding="utf-8")
                return str(path)
            for role in ("baseline", "candidate"):
                run, jobs, plan, gate = self.inputs(baseline=role == "baseline")
                args = ["--run", save("run", run), "--jobs", save("jobs", jobs),
                        "--gate-report", save("gate", gate), "--cache-state", "warm"]
                with redirect_stdout(io.StringIO()) as output:
                    self.assertEqual(timing.main(args), 0)
                legacy = json.loads(output.getvalue())
                self.assertEqual(legacy["gate_report_identity"]["tested_sha"], gate["tested_sha"])
                self.assertIsNone(legacy["context"]["workload_sha256"])
                with redirect_stdout(io.StringIO()) as output:
                    self.assertEqual(timing.main([*args, "--ci-plan", save("plan", plan)]), 0)
                save(role, json.loads(output.getvalue()))
            pair = ["--candidate", str(directory / "candidate"), "--baseline", str(directory / "baseline"),
                    "--candidate-commit", save("commit", self.commit)]
            with redirect_stdout(io.StringIO()) as output:
                self.assertEqual(timing.main(pair), 0)
            self.assertTrue(json.loads(output.getvalue())["comparable"])
            with redirect_stdout(io.StringIO()) as output:
                self.assertEqual(timing.main([*pair, "--format", "markdown"]), 0)
            self.assertIn("Time to Kernel completion</code> | 40 s | 35 s | -5 s", output.getvalue())
            self.assertIn("checks / scan", output.getvalue())


if __name__ == "__main__":
    unittest.main()
