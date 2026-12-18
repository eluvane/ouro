"""Scheduled Full health checks against saved GitHub response shapes."""
from __future__ import annotations

from contextlib import chdir, redirect_stdout
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from io import StringIO
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import ci_full_health as health

NOW = datetime(2026, 12, 2, 3, 17, tzinfo=UTC)
REPO = "example/ouro"
BRANCH = "main"
SHA = "a" * 40


def run(run_id=10, *, hours=22, state="completed", conclusion="success"):
    return {"id": run_id, "run_attempt": 1, "head_sha": SHA, "event": "schedule",
            "head_branch": BRANCH, "path": health.WORKFLOW, "repository": {"full_name": REPO},
            "head_repository": {"full_name": REPO}, "created_at": (NOW - timedelta(hours=hours)).isoformat(),
            "status": state, "conclusion": conclusion}


def job(source, *, name="Full", outcome="success", proof="success", age=21):
    finished = (NOW - timedelta(hours=age)).isoformat()
    return {"id": 100 + source["id"], "run_id": source["id"], "run_attempt": source["run_attempt"],
            "head_sha": source["head_sha"], "name": name, "status": "completed", "conclusion": outcome,
            "completed_at": finished, "steps": [{"name": health.PROOF_STEP, "status": "completed", "conclusion": proof}]}


class ScheduledFullHealthTests(unittest.TestCase):
    def test_api_query_deadline(self):
        with patch.object(health.subprocess, "run") as call:
            call.return_value.returncode = 0
            call.return_value.stdout = b"{}"
            for options, deadline in (({}, 45), ({"timeout": 6}, 6)):
                self.assertEqual(health.api("repos/example/ouro", **options), {})
                self.assertEqual(call.call_args.kwargs["timeout"], deadline)

    def observe(self, runs, jobs):
        def query(path, *fields, pages=False):
            if "/workflows/" in path:
                self.assertEqual(path, f"repos/{REPO}/actions/workflows/ouro-nightly-full.yml/runs")
                self.assertEqual(fields[:3], ("event=schedule", "branch=main", "per_page=1"))
                self.assertFalse(pages)
                selected = runs[fields[3] if len(fields) == 4 else "latest"]
                return {"workflow_runs": [selected] if selected else [], "total_count": int(bool(selected))}
            self.assertTrue(pages)
            self.assertEqual(fields, ("per_page=100",))
            for number, rows in jobs.items():
                if path == f"repos/{REPO}/actions/runs/{number}/attempts/1/jobs":
                    return [{"total_count": len(rows), "jobs": rows}]
            raise AssertionError(f"unexpected attempt lookup: {path}")

        state, lines = health.observe(query, REPO, BRANCH, "https://github.com", NOW)
        return state, "\n".join(lines)

    def test_recent_complete_and_new_run_in_progress(self):
        current = run()
        state, message = self.observe({"latest": current}, {10: [job(current)]})
        self.assertTrue(state)
        self.assertIn("21.0 hours ago", message)
        for state_name in ("queued", "in_progress"):
            pending = run(11, hours=1, state=state_name, conclusion=None)
            state, message = self.observe({"latest": pending, "status=completed": current}, {10: [job(current)]})
            self.assertTrue(state)
            self.assertIn(state_name, message)
            self.assertIn("run 10, attempt 1", message)

    def test_missing_and_stale_schedules(self):
        pending = run(state="queued", conclusion=None)
        for inputs in ({"latest": None}, {"latest": pending, "status=completed": None}):
            self.assertFalse(self.observe(inputs, {})[0])
        current = run(hours=48)
        self.assertTrue(self.observe({"latest": current}, {10: [job(current, age=47)]})[0])
        old = run(hours=49)
        for completion_age in (48.5, 1):
            state, message = self.observe({"latest": old}, {10: [job(old, age=completion_age)]})
            self.assertFalse(state)
            self.assertIn("older than 48 hours", message)

    def test_new_failure_is_not_hidden_by_earlier_success(self):
        old = run(9)
        for status in ("failure", "cancelled"):
            current = run(hours=2, conclusion=status)
            jobs = [] if status == "cancelled" else [job(current, name="nightly (kernel, windows-latest)", outcome=status, age=1)]
            state, message = self.observe({"latest": current, "status=success": old}, {10: jobs, 9: [job(old)]})
            self.assertFalse(state)
            self.assertIn(status, message)
            self.assertIn("Last verified", message)
            if jobs:
                self.assertIn("actions/runs/10/job/110", message)

    def test_only_the_scheduled_aggregate_counts(self):
        current = run()
        for change in ({"event": "workflow_dispatch"}, {"path": ".github/workflows/ouro-release.yml"},
                       {"head_branch": "topic"}, {"head_repository": {"full_name": "other/ouro"}}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.observe({"latest": {**current, **change}}, {})
        for jobs in ([], [job(current, name="kernel")], [job(current, outcome="skipped")],
                     [job(current, proof="skipped")]):
            self.assertFalse(self.observe({"latest": current}, {10: jobs})[0])
        foreign = deepcopy(job(current))
        foreign["head_sha"] = "b" * 40
        with self.assertRaises(ValueError):
            self.observe({"latest": current}, {10: [foreign]})

    def test_api_failure_is_visible(self):
        with tempfile.TemporaryDirectory() as work:
            target = Path(work) / "summary"
            env = {"DEFAULT_BRANCH": BRANCH, "GITHUB_EVENT_NAME": "schedule", "GITHUB_REF": "refs/heads/main",
                   "GITHUB_REPOSITORY": REPO, "GITHUB_SERVER_URL": "https://github.com", "GITHUB_STEP_SUMMARY": str(target)}
            with (patch.dict(os.environ, env), patch.object(health, "api", side_effect=ValueError("API unavailable")),
                  redirect_stdout(StringIO()) as output):
                self.assertEqual(health.main(["observe"]), 1)
            self.assertIn("::error", output.getvalue())
            self.assertIn("API unavailable", target.read_text(encoding="utf-8"))

    def test_observer_is_independent_of_publication(self):
        import re

        from ci_gate import workflow_field, workflow_job, workflow_needs

        workflows = health.ROOT / ".github/workflows"
        text = (workflows / "ouro-health.yml").read_text(encoding="utf-8")
        self.assertIn("cron: '17 8 * * *'", text)
        observer = "scheduled-full-health"
        section = workflow_job(text, observer)
        self.assertEqual(workflow_field(section, "if", 4), "${{ github.event_name == 'schedule' }}")
        self.assertEqual(workflow_field(section, "permissions", 4).splitlines(), ["actions: read", "contents: read"])
        self.assertFalse(workflow_needs(section))
        self.assertIn("run: python3 scripts/ci_full_health.py observe", section)
        self.assertIn("run: python3 scripts/ci_timing_report.py --observe-ci", section)
        text = (workflows / "ouro-release.yml").read_text(encoding="utf-8")
        self.assertNotIn(observer, text)
        for name in re.findall(r"^  ([a-z0-9-]+):$", text.partition("\njobs:\n")[2], re.MULTILINE):
            self.assertNotIn(observer, workflow_needs(workflow_job(text, name)))

    def test_failure_summary_names_the_gate_and_unfinished_fixture(self):
        with tempfile.TemporaryDirectory() as work, chdir(work):
            env = {"GITHUB_SHA": SHA, "GITHUB_RUN_ID": "10", "GITHUB_RUN_ATTEMPT": "1", "GITHUB_REPOSITORY": REPO,
                   "GITHUB_SERVER_URL": "https://github.com", "CHECK_GROUP": "compiler-1", "FULL_NEEDS": "{}"}
            target = Path("_build/ci/full-group/ci-summary.json")
            target.parent.mkdir(parents=True)
            target.write_text(json.dumps({"blocking_failures": [{"name": "compiler-checking-1"}]}), encoding="utf-8")
            shard = Path("_build/compiler_check_suite_1/shard.json")
            shard.parent.mkdir()
            shard.write_text(json.dumps({"gate": "compiler-checking-1", "revision": SHA, "run_id": "10", "run_attempt": "1",
                                         "fixture_ids": ["tests/a.ouro", "tests/b.ouro"],
                                         "completed_fixture_ids": ["tests/a.ouro"]}), encoding="utf-8")
            with patch.dict(os.environ, env), patch.object(health, "checked_commit", return_value=SHA):
                summary = "\n".join(health.incident(target))
            for entry in (SHA, "compiler-checking-1", "gate.log", "tests/b.ouro", "actions/runs/10"):
                self.assertIn(entry, summary)


class MainIncidentTests(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.results = Path(work.name) / "results"
        self.results.mkdir()
        self.plan = {"tested_sha": SHA, "jobs": {
            "checker": {"workflow_job": "validation", "gate_ids": ["kernel-hardening", "stage-audit"]},
            "analysis": {"workflow_job": "validation", "gate_ids": ["lint"]},
            "docs": {"workflow_job": "docs", "gate_ids": ["doc-check"]},
        }}
        self.digest = health.hash_json(self.plan)
        self.plan_path = self.results.parent / "plan.json"
        self.plan_path.write_text(json.dumps(self.plan), encoding="utf-8")
        self.needs = {"validation": {"result": "failure"}, "docs": {"result": "success"}, "paths": {"result": "success"}}
        env = {"GITHUB_SHA": SHA, "GITHUB_RUN_ID": "10", "GITHUB_RUN_ATTEMPT": "2", "GITHUB_REPOSITORY": REPO,
               "GITHUB_SERVER_URL": "https://github.com", "CHECK_GROUP": "Kernel", "PLAN_DIGEST": self.digest,
               "FULL_NEEDS": json.dumps(self.needs)}
        self.enterContext(patch.dict(os.environ, env))
        self.enterContext(patch.object(health, "checked_commit", return_value=SHA))

    def write_report(self, job_id, attempt, *, passed=False):
        name = self.plan["jobs"][job_id]["gate_ids"][0]
        row = {"name": name, "status": "pass" if passed else "fail", "blocking": True, "returncode": int(not passed),
               "log": f"_build/ci/{job_id}/{name}/gate.log"}
        document = {"kind": health.REPORT_KIND, "job_id": job_id, "tested_sha": SHA, "plan_digest": self.digest,
                    "build_identity": {"run_id": "10", "run_attempt": str(attempt)}, "pass": passed, "gates": [row],
                    "preparation": [], "blocking_failures": [] if passed else [row], "not_run": []}
        path = self.results / f"ci-result-{attempt}-{job_id}" / "ci-summary.json"
        path.parent.mkdir(exist_ok=True)
        path.write_text(json.dumps(document), encoding="utf-8")
        return path, document

    def test_latest_available_failure_with_same_run_plan_and_job(self):
        self.write_report("analysis", 1)
        self.write_report("analysis", 2, passed=True)
        self.write_report("docs", 1)
        path, report = self.write_report("checker", 1)
        report["not_run"] = ["stage-audit"]
        path.write_text(json.dumps(report), encoding="utf-8")
        self.write_report("checker", 3, passed=True)
        value = "\n".join(health.incident(None, self.results))
        for expected in ("actions/runs/10", "`validation` ended with `failure`", "`checker` attempt 1",
                         "_build/ci/checker/kernel-hardening/gate.log", "no terminal result for stage-audit"):
            self.assertIn(expected, value)
        for absent in ("lint", "doc-check", "attempt 3", self.digest):
            self.assertNotIn(absent, value)

    def test_incident_cli_uses_the_explicit_downloaded_plan(self):
        self.write_report("checker", 2)
        nested = self.results.parent / "plan" / "plan.json"
        nested.parent.mkdir()
        for selected, sibling, expected in ((self.plan, {}, True), ({}, self.plan, False)):
            nested.write_text(json.dumps(selected), encoding="utf-8")
            self.plan_path.write_text(json.dumps(sibling), encoding="utf-8")
            with redirect_stdout(StringIO()) as output:
                self.assertEqual(health.main(["incident", "--reports", str(self.results), "--plan", str(nested)]), 0)
            self.assertEqual("kernel-hardening" in output.getvalue(), expected)

    def test_reject_foreign_or_inconsistent_report_without_changing_other_jobs(self):
        self.write_report("analysis", 2)
        self.write_report("checker", 1)
        path, report = self.write_report("checker", 2)
        for field in ({"tested_sha": "b" * 40}, {"plan_digest": "0" * 64}, {"job_id": "analysis"},
                      {"build_identity": {"run_id": "11", "run_attempt": "2"}},
                      {"build_identity": {"run_id": "10", "run_attempt": "1"}},
                      {"kind": "other"}, {"gates": []}, {"pass": True},
                      {"blocking_failures": [{**report["gates"][0], "log": "_build/unrelated.log"}]},
                      {"gates": [{"name": "unplanned", "status": "fail", "blocking": True}],
                       "blocking_failures": [{"name": "unplanned", "status": "fail", "blocking": True}]}):
            with self.subTest(field=field):
                path.write_text(json.dumps({**report, **field}), encoding="utf-8")
                lines = "\n".join(health.downloaded_failures(self.results, SHA, self.needs))
                self.assertIn("`lint`", lines)
                self.assertNotIn("checker", lines)
                self.assertNotIn("unplanned", lines)
        for corrupt in ("{", ""):
            path.write_text(corrupt, encoding="utf-8")
            self.assertFalse(any("checker" in line for line in health.downloaded_failures(self.results, SHA, self.needs)))
        path.unlink()
        self.assertFalse(any("checker" in line for line in health.downloaded_failures(self.results, SHA, self.needs)))

    def test_absent_or_mismatched_plan_keeps_job_outcome_and_link(self):
        self.write_report("checker", 2)
        for plan_text in ("{}", None):
            if plan_text is None:
                self.plan_path.unlink()
            else:
                self.plan_path.write_text(plan_text, encoding="utf-8")
            value = "\n".join(health.incident(None, self.results))
            self.assertIn("actions/runs/10", value)
            self.assertIn("`validation` ended with `failure`", value)
            self.assertIn("Require every selected validation job", value)
            self.assertNotIn("kernel-hardening", value)


if __name__ == "__main__":
    unittest.main()
