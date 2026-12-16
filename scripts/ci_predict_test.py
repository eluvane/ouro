from __future__ import annotations

import io
import json
import os
import unittest
from contextlib import redirect_stdout
from types import SimpleNamespace
from unittest.mock import patch

import ci_gate as ci
import ci_predict as predict
from repo_support import hash_json

BASE, HEAD, SOURCE = "a" * 40, "b" * 40, "c" * 40
FILE = "compiler/extract.ouro"
GATES = (predict.LINT, "parity", "parity-smoke")


def selected():
    return ci.PathSelection("changed", True, False, False, False, (FILE,), gates=GATES, lint_sources=(FILE,))


class PredictionTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, {"OURO_CI_PREPARED_TOOLS": "with-smith"}))
        self.cc = self.enterContext(patch.object(ci, "compiler_input_key", side_effect=AssertionError("compiler probe")))

    def test_projection_preserves_hosted_coverage_but_cannot_certify_it(self):
        kwargs = {"pr_head": SOURCE, "dependency_review": True, "pull_request": True}
        plan, outputs = ci.hosted_job_plan(selected(), BASE, HEAD, **kwargs)
        self.cc.assert_not_called()
        self.assertNotIn("compiler_input_key", plan)
        self.assertNotIn("plan_digest", outputs)
        with patch.object(ci, "compiler_input_key", return_value="1" * 64) as key:
            actual, values = ci.hosted_plan(selected(), BASE, HEAD, **kwargs)
        key.assert_called_once_with()
        self.assertEqual(actual, {**plan, "compiler_input_key": "1" * 64})
        self.assertEqual(values, {**outputs, "compiler_input_key": "1" * 64, "plan_digest": hash_json(actual)})

    def test_local_layers_keep_reverted_index_change_and_both_rename_paths(self):
        records = "MM src.ouro\0D  old.ouro\0?? new file.ouro\0 M unstaged.ouro\0"
        with patch.object(predict, "git", return_value=records):
            self.assertEqual(predict.local_changes(), {
                "staged": ["src.ouro", "old.ouro"], "unstaged": ["src.ouro", "unstaged.ouro"],
                "untracked": ["new file.ouro"],
            })
        with patch.object(predict, "git", return_value="UU src.ouro\0"), self.assertRaisesRegex(ValueError, "conflict"):
            predict.local_changes()

    def invoke(self, event, *extra, layers="", parents=None, reason=""):
        def fake_git(_root, *args):
            if args[0] == "rev-parse":
                return {"HEAD": HEAD, "base": BASE, "source": SOURCE}[args[-1].split("^")[0]]
            if args[0] == "show":
                return parents or f"{BASE} {SOURCE}"
            if args[0] == "status":
                return layers
            raise AssertionError(args)

        output = io.StringIO()
        with (patch.object(predict, "git", side_effect=fake_git),
              patch.object(ci, "hosted_selection", return_value=(selected(), False, reason)) as selection,
              redirect_stdout(output)):
            code = predict.main(["--json", "--base", "base", "--event", event, *extra])
        self.cc.assert_not_called()
        return code, json.loads(output.getvalue()), selection

    def test_pr_push_and_merge_group_use_the_planned_commands_and_workflow(self):
        for event, source, flags in (
            ("pull_request", SOURCE, ["--pr-head", "source"]),
            ("push", None, []),
            ("merge_group", HEAD, []),
        ):
            with self.subTest(event=event):
                code, report, selection = self.invoke(event, "--head", "HEAD", *flags)
                self.assertEqual(code, 0)
                selection.assert_called_once_with(BASE, HEAD, source)
                self.assertEqual(report["coverage"], "partial")
                self.assertEqual(report["aggregate"]["result"], "pending")
                self.assertIn("always()", report["aggregate"]["if"])
                jobs = {row["group"]: row for row in report["jobs"]}
                self.assertEqual(sorted(jobs), report["plan"]["required_jobs"])
                lint = jobs["analyzer-lint"]
                self.assertEqual(lint["matrix"]["group"], "analyzer-lint")
                self.assertEqual(lint["workflow_job"], "quick-firewall")
                self.assertEqual(lint["needs"], ["host-compiler", "paths"])
                self.assertEqual(lint["evidence"], "unknown")
                self.assertEqual(lint["execution"], "not_run")
                families = ["--family", "language"]
                if event != "pull_request":
                    families += ["--family", "style"]
                self.assertEqual(lint["commands"][predict.LINT],
                                 ["sh", "scripts/ouro1.sh", "lint", "--deny", *families, "--", FILE])
                self.assertEqual(jobs["checks-parity"]["commands"]["parity"], ["sh", "scripts/parity_suite.sh"])
                self.assertEqual(jobs["host-compiler"]["gate_ids"], [])

    def test_pr_estimate_is_not_a_tested_merge(self):
        code, report, _ = self.invoke("pull_request")
        self.assertEqual(code, 2)
        self.assertEqual(report["pr_head_sha"], HEAD)
        self.assertIsNone(report["tested_sha"])
        self.assertIn("merge SHA", report["gaps"][0])
        self.assertNotIn("tested_sha", report["plan"])

    def test_scoped_plan_uses_merge_paths_and_source_manifest(self):
        with (patch.object(ci, "changed_paths", side_effect=[([FILE], ""), (["site/package.json"], "")]) as diff,
              patch.object(ci, "contains_integration_base", return_value=True),
              patch.object(ci, "hosted_pr_selection", return_value=selected()) as select):
            _, review, reason = ci.hosted_selection(BASE, HEAD, SOURCE)
        self.assertEqual([call.args for call in diff.call_args_list], [(BASE, HEAD), (BASE, SOURCE)])
        select.assert_called_once_with([FILE], full=False, docs_text=False)
        self.assertEqual((review, reason), (True, ""))

    def test_missing_integration_base_keeps_conservative_route(self):
        with (patch.object(ci, "changed_paths", return_value=([FILE], "")),
              patch.object(ci, "contains_integration_base", return_value=False),
              patch.object(ci, "hosted_pr_selection", return_value=selected()) as select):
            decision, review, reason = ci.hosted_selection(BASE, HEAD, SOURCE)
        select.assert_called_once_with([], full=False, docs_text=False)
        self.assertTrue(review)
        self.assertIn("cannot verify", reason)
        self.assertEqual(decision.reason, reason)

    def test_snapshot_change_discards_prediction(self):
        first = {"staged": [], "unstaged": [], "untracked": []}
        with patch.object(predict, "local_changes", side_effect=[first, {**first, "unstaged": [FILE]}]):
            code, report, _ = self.invoke("push")
        self.assertEqual(code, 2)
        self.assertNotIn("jobs", report)
        self.assertIn("checkout changed", report["gaps"][0])

    def test_edit_to_already_dirty_file_discards_prediction(self):
        with patch.object(predict, "local_snapshot", side_effect=[{FILE: (1,)}, {FILE: (2,)}]):
            code, report, _ = self.invoke("push", layers=f" M {FILE}\0")
        self.assertEqual(code, 2)
        self.assertNotIn("jobs", report)
        self.assertIn("checkout changed", report["gaps"][0])

    def test_parity_risk_is_not_a_reproduced_failure(self):
        plan, outputs = ci.hosted_job_plan(selected(), BASE, HEAD, pr_head=None, dependency_review=False)
        plan["changed_paths"].append("scripts/ouro1.sh")
        jobs, _ = predict.describe_jobs(plan, outputs)
        parity = next(row for row in jobs if "parity" in row["gate_ids"])
        self.assertEqual((parity["evidence"], parity["execution"]), ("risk", "not_run"))
        host = next(row for row in jobs if row["group"] == "host-compiler")
        self.assertIn("docs-compiler", host["step_if"])

    def test_unknown_impact_does_not_change_scoped_lint(self):
        with patch("ci_predict_imports.import_impact", return_value={"roots": ["tools/extra.ouro"], "issues": ["missing"]}):
            code, report, _ = self.invoke("push", "--impact")
        self.assertEqual((code, report["gaps"]), (2, ["missing"]))
        self.assertEqual(report["plan"]["lint_sources"], [FILE])
        self.assertEqual(report["selection"], "planned")

    def test_refuse_mismatched_event_inputs_before_planning(self):
        for event, args in (
            ("push", ["--pr-head", "source"]), ("push", ["--head", "source"]),
            ("pull_request", ["--head", "HEAD"]),
            ("pull_request", ["--head", "HEAD", "--pr-head", "source"]),
            ("merge_group", ["--pr-head", "source"]),
        ):
            code, report, selection = self.invoke(event, *args, parents=f"{SOURCE} {BASE}")
            self.assertEqual((code, report["selection"]), (2, "unknown"))
            selection.assert_not_called()

    def test_approximation_preserves_uncommitted_layers_and_missing_diff(self):
        code, report, _ = self.invoke("push", layers="?? new.ouro\0", reason="oversized diff")
        self.assertEqual(code, 2)
        self.assertEqual(report["local_changes"]["untracked"], ["new.ouro"])
        self.assertIn("oversized diff", report["gaps"])

    def test_worktree_includes_new_and_deleted_paths_without_claiming_a_sha(self):
        args = SimpleNamespace(worktree=True)
        gaps = []
        with (patch.object(predict, "git", return_value="old.ouro\0site/package.json\0"),
              patch.object(ci, "hosted_pr_selection", return_value=selected()) as select):
            _, review = predict.selection_for_checkout(args, BASE, HEAD, SOURCE, {"untracked": ["new.ouro"]}, gaps)
        select.assert_called_once_with(["new.ouro", "old.ouro", "site/package.json"])
        self.assertTrue(review)
        self.assertTrue(gaps)

    def test_invalid_probe_never_runs(self):
        with patch("ci_predict_probe.probe_lint") as probe:
            for path, layers in [("unselected.ouro", ""), (FILE, " M changed.ouro\0")]:
                code, report, _ = self.invoke("push", "--probe", predict.LINT, "--", path, layers=layers)
                self.assertEqual(code, 2)
                self.assertTrue(report["gaps"])
            probe.assert_not_called()

    def test_file_result_never_claims_full_job_execution(self):
        for result, evidence, status in [("pass", "unknown", 0), ("fail", "reproduced", 1), ("error", "unknown", 2)]:
            probe_report = {"result": result, "evidence": evidence, "execution": "ran", "reason": "one file"}
            with patch("ci_predict_probe.probe_lint", return_value=probe_report) as probe:
                code, report, _ = self.invoke("push", "--probe", predict.LINT, "--", FILE)
                lint = next(j for j in report["jobs"] if j["group"] == "analyzer-lint")
                probe.assert_called_once_with(lint["planned_commands"][predict.LINT], FILE)
                self.assertEqual((code, lint["execution"], lint["evidence"]), (status, "not_run", evidence))
                self.assertEqual(lint["probes"][0]["scope"], "file")
                self.assertEqual(report["coverage"], "partial")


if __name__ == "__main__":
    unittest.main()
