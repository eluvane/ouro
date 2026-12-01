"""Full admission tests using the current registry and synthetic gate results."""
from __future__ import annotations

from copy import deepcopy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from ci_full import FULL_JOBS, ROOT, full_manifest, verify_full
import ci_policy_receipt
from ci_results import REPORT_KIND
from compiler_shards import fixture_plan
from repo_support import hash_json


class FullAdmissionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        directory = tempfile.TemporaryDirectory()
        cls.addClassCleanup(directory.cleanup)
        root = Path(directory.name)
        cls.reports = root / "reports"
        cls.docker = root / "docker"
        cls.docker.mkdir()
        cls.sha = "a" * 40
        producer = {"key_Linux": "1" * 64, "sha256_Linux": "2" * 64,
                    "key_Windows": "3" * 64, "sha256_Windows": "4" * 64}
        cls.reference_plan = full_manifest(cls.sha, producer)
        cls.digest = hash_json(cls.reference_plan)
        cls.reference_needs = {name: {"result": "success", "outputs": {}} for name in FULL_JOBS}
        cls.reference_needs["groups"]["outputs"] = {"full": "true", "tested_sha": cls.sha}
        cls.reference_needs["host-compiler"]["outputs"] = producer
        cls.reference_needs["manifest"]["outputs"] = {"digest": cls.digest}
        cls.reference_needs["docker-site-editor"]["outputs"] = {"artifact": "full-docker-site-editor-17-1"}
        for job, coverage in cls.reference_plan["jobs"].items():
            if not coverage["gate_ids"]:
                continue
            platform, group = job.split("-", 1)
            report = {
                "kind": REPORT_KIND, "profile": "nightly", "group": group,
                "job_id": job, "tested_sha": cls.sha, "plan_digest": cls.digest,
                "build_identity": {"run_id": "17", "run_attempt": "1",
                                   "compiler_sha256": cls.reference_plan["compiler_sha256"][platform]},
                "pass": True, "not_run": [], "informational_skips": [], "blocking_failures": [], "preparation": [],
                "gates": [{"name": gate, "blocking": True, "status": "pass", "returncode": 0,
                           "fixture_ids": coverage["fixture_ids"] if gate.startswith("compiler-checking-") else []}
                          for gate in coverage["gate_ids"]],
            }
            rows = {row["name"]: row for row in report["gates"]}
            children = rows.keys() & ci_policy_receipt.PROFILES.keys()
            if "host-bound-inventory" in rows and children:
                parent = "5" * 64
                rows["host-bound-inventory"]["native_policy_sha256"] = parent
                source = ci_policy_receipt.PARENT_REPORT.as_posix()
                for child in children:
                    rows[child]["command"] = [
                        "python", "scripts/ci_policy_receipt.py", "--gate", child, "--report", source,
                        "--sha256", parent, "--plan-digest", cls.digest, "--out", ci_policy_receipt.PROFILES[child][1],
                    ]
                    rows[child]["native_policy_source"] = {
                        "gate": "host-bound-inventory", "profile": ci_policy_receipt.PARENT_PROFILE, "report": source,
                        "report_sha256": parent, "tool_sha256": "6" * 64, "plan_digest": cls.digest,
                        "tested_sha": cls.sha, "run_id": "17", "run_attempt": "1",
                    }
            path = cls.reports / f"full-result-1-{job}" / "ci-summary.json"
            path.parent.mkdir(parents=True)
            path.write_text(json.dumps(report), encoding="utf-8")
        for name in ("source-before", "source-after"):
            (cls.docker / (name + ".sha256")).write_bytes(b"fixture hash inventory\n")
        (cls.docker / "result.txt").write_text(f"returncode=0\nsource_commit={cls.sha}\nelapsed_s=2\n",
                                              encoding="utf-8")

    def setUp(self) -> None:
        self.plan = deepcopy(self.reference_plan)
        self.needs = deepcopy(self.reference_needs)

    def verify(self) -> str:
        return verify_full(self.plan, self.needs, self.reports, self.docker,
                           tested_sha=self.sha, run_id="17", run_attempt="2")

    def test_complete_prior_attempt(self) -> None:
        self.assertEqual(self.verify(), self.digest)

    def test_missing_and_cancelled_jobs(self) -> None:
        for job in FULL_JOBS:
            for result in ("skipped", "failure", "cancelled"):
                with self.subTest(job=job, result=result), self.assertRaises(ValueError):
                    self.needs[job]["result"] = result
                    self.verify()
                self.needs[job]["result"] = "success"
        self.needs["groups"]["outputs"]["full"] = "false"
        with self.assertRaises(ValueError):
            self.verify()

    def test_incomplete_plan_or_changed_source(self) -> None:
        self.needs["groups"]["outputs"]["tested_sha"] = "b" * 40
        with self.assertRaises(ValueError):
            self.verify()
        self.needs["groups"]["outputs"]["tested_sha"] = self.sha
        self.plan["jobs"].pop("windows-trust")
        self.needs["manifest"]["outputs"]["digest"] = hash_json(self.plan)
        with self.assertRaises(ValueError):
            self.verify()

    def test_overlap_or_gap_in_fixture_assignment(self) -> None:
        shards = fixture_plan(ROOT)
        shards["compiler-checking-1"][0] = shards["compiler-checking-2"][0]
        with patch("ci_full.fixture_plan", return_value=shards), self.assertRaises(ValueError):
            full_manifest(self.sha, self.needs["host-compiler"]["outputs"])

    def test_incomplete_or_replayed_group(self) -> None:
        job = "linux-compiler-1"
        path = self.reports / ("full-result-1-" + job) / "ci-summary.json"
        self.addCleanup(path.write_bytes, path.read_bytes())
        source = json.loads(path.read_text(encoding="utf-8"))
        changes = (
            {"not_run": ["compiler-checking-1"]}, {"informational_skips": ["unexpected"]}, {"gates": []},
            {"gates": [{**source["gates"][0], "fixture_ids": []}]}, {"tested_sha": "b" * 40},
            {"plan_digest": "0" * 64}, {"group": "compiler-2"},
            {"build_identity": {**source["build_identity"], "compiler_sha256": self.plan["compiler_sha256"]["windows"]}},
        )
        for change in changes:
            with self.subTest(field=next(iter(change))), self.assertRaises(ValueError):
                path.write_text(json.dumps({**source, **change}), encoding="utf-8")
                self.verify()
        path.unlink()
        with self.assertRaises(ValueError):
            self.verify()

    def test_wrong_or_missing_docker_result(self) -> None:
        self.needs["docker-site-editor"]["outputs"]["artifact"] = "full-docker-site-editor-18-1"
        with self.assertRaises(ValueError):
            self.verify()
        self.needs["docker-site-editor"]["outputs"]["artifact"] = "full-docker-site-editor-17-1"
        path = self.docker / "result.txt"
        self.addCleanup(path.write_bytes, path.read_bytes())
        path.write_text("returncode=0\nsource_commit=other\nelapsed_s=2\n", encoding="utf-8")
        with self.assertRaises(ValueError):
            self.verify()
        path.unlink()
        with self.assertRaises(FileNotFoundError):
            self.verify()


def evidence_tests() -> None:
    suite = unittest.defaultTestLoader.loadTestsFromTestCase(FullAdmissionTests)
    if not unittest.TextTestRunner(verbosity=0).run(suite).wasSuccessful():
        raise ValueError("Full admission self-tests failed")


if __name__ == "__main__":
    unittest.main()
