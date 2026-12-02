"""Offline examples of GitHub attempt and local report timing."""
from __future__ import annotations

import base64
from contextlib import redirect_stdout
from copy import deepcopy
import io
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


if __name__ == "__main__":
    unittest.main()
