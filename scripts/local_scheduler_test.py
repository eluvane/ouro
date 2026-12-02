#!/usr/bin/env python3
"""Scheduler limits under CPU affinity, Linux cgroups and parent allocations."""
from __future__ import annotations

from contextlib import contextmanager, redirect_stderr, redirect_stdout
from io import StringIO
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import ci_pr_resources
import local_scheduler as scheduler


@contextmanager
def scheduler_host(slots):
    with (patch.object(scheduler, "cpu_capacity", return_value=slots),
          patch.object(scheduler, "cgroup_memory_mib", return_value=None), patch.dict(os.environ)):
        for name in (scheduler.JOBS_ENV, scheduler.MEMORY_ENV, "OURO_FRONTEND_JOBS", "RAYON_NUM_THREADS"):
            os.environ.pop(name, None)
        yield


class CgroupTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.proc = self.root / "proc"
        self.proc.mkdir()

    def mount(self, kind, controllers, root, name):
        directory = self.root / name
        directory.mkdir()
        target = directory.as_posix().replace(" ", r"\040")
        with (self.proc / "mountinfo").open("a", encoding="utf-8") as file:
            file.write(f"31 20 0:27 {root} {target} rw - {kind} none rw,{controllers}\n")
        return directory

    def limits(self, path, **values):
        path.mkdir(parents=True, exist_ok=True)
        for name, value in values.items():
            (path / name).write_text(value + "\n", encoding="ascii")

    def read_membership(self, content):
        (self.proc / "cgroup").write_text(content, encoding="utf-8")
        read = scheduler.cgroup_directories
        return patch.object(scheduler, "cgroup_directories", side_effect=lambda name: read(name, self.proc))

    def test_v2_ancestor_cpu_and_remaining_group_memory(self):
        mount = self.mount("cgroup2", "nsdelegate", "/runner", "control groups")
        self.limits(mount, **{"cpu.max": "max 100000", "memory.max": "max"})
        self.limits(mount / "team", **{"cpu.max": "290000 100000", "memory.max": str(8 * 1024 * scheduler.MIB),
                                      "memory.current": str(3 * 1024 * scheduler.MIB)})
        self.limits(mount / "team/job", **{"cpu.max": "800000 100000", "memory.max": "max"})
        with (self.read_membership("0::/runner/team/job\n"), patch.dict(os.environ, {}, clear=True),
              patch.object(os, "cpu_count", return_value=16),
              patch.object(os, "sched_getaffinity", create=True, return_value=set(range(8))) as affinity,
              patch.object(scheduler, "available_memory_mb", return_value=32768)):
            self.assertEqual(scheduler.configured_jobs(), 2)
            self.assertEqual(scheduler.bounded_jobs(19), 2)
            affinity.return_value = {4}
            self.assertEqual(scheduler.bounded_jobs(19), 1)
            self.assertEqual(scheduler.available_memory_mib(), 4096)
            with patch.dict(os.environ, {scheduler.MEMORY_ENV: "6144"}):
                self.assertEqual(scheduler.available_memory_mib(), 5120)
            self.limits(mount / "team/job", **{"cpu.max": "10000 100000", "memory.max": str(scheduler.MIB),
                                               "memory.current": str(2 * scheduler.MIB)})
            self.assertEqual(scheduler.cgroup_cpu_slots(), 1)
            self.assertEqual(scheduler.available_memory_mib(minimum_mib=3072), 0)

    def test_v1_controllers_and_namespace_root(self):
        cpu = self.mount("cgroup", "cpu,cpuacct", "/host/runner", "cpu")
        memory = self.mount("cgroup", "memory", "/host/runner", "memory")
        self.limits(cpu, **{"cpu.cfs_quota_us": "35000", "cpu.cfs_period_us": "10000"})
        self.limits(cpu / "worker", **{"cpu.cfs_quota_us": "-1"})
        unlimited = ((1 << 63) - 1) // scheduler.PAGESIZE * scheduler.PAGESIZE
        self.limits(memory, **{"memory.limit_in_bytes": str(unlimited)})
        self.limits(memory / "worker", **{"memory.limit_in_bytes": str(4096 * scheduler.MIB),
                                          "memory.usage_in_bytes": str(512 * scheduler.MIB)})
        with self.read_membership("2:cpu,cpuacct:/worker\n3:memory:/worker\n"):
            self.assertEqual(scheduler.cgroup_cpu_slots(), 3)
            self.assertEqual(scheduler.cgroup_memory_mib(), 3584)
        with self.read_membership("2:cpu,cpuacct:/\n3:memory:/\n"):
            self.assertIsNone(scheduler.cgroup_memory_mib())

    def test_unlimited_and_invalid_active_limits(self):
        mount = self.mount("cgroup2", "", "/", "unified")
        self.limits(mount, **{"cpu.max": "max 100000", "memory.max": "max"})
        with self.read_membership("0::/\n"):
            self.assertIsNone(scheduler.cgroup_cpu_slots())
            self.assertIsNone(scheduler.cgroup_memory_mib())
            self.limits(mount, **{"cpu.max": "100000 0", "memory.max": "100000"})
            self.assertEqual(scheduler.cgroup_cpu_slots(), 1)
            self.assertEqual(scheduler.cgroup_memory_mib(), 0)
            with patch.object(Path, "read_text", side_effect=PermissionError("cannot read cgroup")), self.assertRaises(PermissionError):
                scheduler.cgroup_memory_mib()


class AllocationTests(unittest.TestCase):
    def test_nested_requests_fit_the_parent_and_host(self):
        with scheduler_host(4), patch.dict(os.environ, {scheduler.JOBS_ENV: "2", scheduler.MEMORY_ENV: "512"}):
            task = scheduler.Task("child", memory_mib=128)
            for requested_memory in (None, 4096):
                leases, stats = scheduler.run_tasks([task], jobs=20, memory_mib=requested_memory,
                                                    run=lambda _task, lease: lease)
                self.assertEqual((stats["jobs"], stats["memory_mib"]), (2, 512))
                self.assertEqual(leases["child"], scheduler.Allocation(2, 256))
            with self.assertRaisesRegex(ValueError, "needs at least 1024 MiB"):
                scheduler.run_tasks([scheduler.Task("large")], jobs=20, memory_mib=8192, run=self.fail)
            with patch.dict(os.environ, {scheduler.JOBS_ENV: "19"}):
                self.assertEqual(scheduler.bounded_jobs(20), 4)

    def test_tool_caps_preserve_independent_limits_and_frozen_environments(self):
        lease = scheduler.Allocation(8, 4096)
        inherited = {scheduler.JOBS_ENV: "4", scheduler.MEMORY_ENV: "2048",
                     "OURO_FRONTEND_JOBS": "1", "RAYON_NUM_THREADS": "2"}
        with patch.dict(os.environ, inherited):
            self.assertEqual(lease.environment(), {**inherited, "OURO_JOBS": "4"})
            self.assertEqual(lease.environment({}), {scheduler.JOBS_ENV: "8", scheduler.MEMORY_ENV: "4096",
                                                     "OURO_JOBS": "8", "OURO_FRONTEND_JOBS": "8", "RAYON_NUM_THREADS": "8"})
            for key, value in (("OURO_FRONTEND_JOBS", "auto"), ("RAYON_NUM_THREADS", "0")):
                self.assertEqual(lease.environment({key: value})[key], "8")
                with self.assertRaisesRegex(ValueError, key):
                    lease.environment({key: "invalid"})

    def test_bootstrap_refuses_insufficient_cgroup_and_keeps_parent_reservation(self):
        import bootstrap_compiler

        with (patch.dict(os.environ, {}, clear=True), patch.object(scheduler, "available_memory_mb", return_value=16384),
              patch.object(scheduler, "cgroup_memory_mib", return_value=None) as quota):
            self.assertIsNone(bootstrap_compiler.allocated_memory())
            quota.return_value = 6144
            self.assertEqual(bootstrap_compiler.allocated_memory(), 5120)
            with patch.dict(os.environ, {scheduler.MEMORY_ENV: "4096"}):
                self.assertEqual(bootstrap_compiler.allocated_memory(), 4096)
            quota.return_value = 3072
            self.assertEqual(bootstrap_compiler.allocated_memory(), 3072)
            for remaining in (3071, 0):
                quota.return_value = remaining
                with self.assertRaisesRegex(RuntimeError, f"effective memory budget is {remaining} MiB"):
                    bootstrap_compiler.allocated_memory()


class HostedPrResourceTests(unittest.TestCase):
    def test_linux_jobs_select_the_budget_before_using_the_compiler(self):
        import ci_gate

        workflow = (ci_gate.ROOT / ".github/workflows/ouro-pr.yml").read_text(encoding="utf-8")
        for name in ("host-compiler", "fast-host", "prepare-test", "prepare-collector", "prepare-repo-gate", "kernel-validation", "docs"):
            with self.subTest(job=name):
                job = ci_gate.workflow_job(workflow, name)
                self.assertEqual(ci_gate.workflow_field(job, "runs-on", 4), "ubuntu-latest")
                self.assertEqual(job.split("      - name: ")[2].splitlines()[0], "Select Linux worker budget")
                budget = ci_gate.workflow_step(job, "Select Linux worker budget")
                self.assertEqual(ci_gate.workflow_field(budget, "OURO_JOBS", 10), "${{ vars.OURO_PR_JOBS || 'auto' }}")
                self.assertEqual(ci_gate.workflow_field(budget, "run", 8), 'python3 scripts/ci_pr_resources.py >> "$GITHUB_ENV"')
        composite = (ci_gate.ROOT / ".github/actions/pr-compiler-group/action.yml").read_text(encoding="utf-8")
        self.assertIn('  steps:\n    - name: Select Linux worker budget\n', composite)
        self.assertNotIn("vars.", composite)
        self.assertIn("OURO_JOBS: ${{ inputs.worker-budget }}", composite)
        self.assertEqual(ci_gate.pr_matrix_contract_failures(workflow), [])
        for name in ("windows-validation", "portable-kernel-smoke"):
            self.assertNotIn("ci_pr_resources.py", ci_gate.workflow_job(workflow, name))

    @contextmanager
    def runner(self, cpu, physical, *, quota=None, env=None):
        with (patch.dict(os.environ, env or {}, clear=True), patch.object(ci_pr_resources.sys, "platform", "linux"),
              patch.object(scheduler, "cpu_capacity", return_value=cpu),
              patch.object(scheduler, "cgroup_memory_mib", return_value=quota),
              patch.object(scheduler, "available_memory_mb", return_value=physical),
              patch.object(ci_pr_resources, "available_memory_mb", return_value=physical)):
            yield

    def test_auto_workers_fit_effective_cpu_and_memory(self):
        cases = ((8, 16384, None, 4, 15360), (2, 16384, None, 2, 15360), (1, 16384, None, 1, 15360),
                 (4, 8192, 7168, 4, 6144), (4, 8192, 7167, 3, 6143), (4, 8192, 4096, 1, 3072),
                 (4, None, 7168, 4, 6144), (4, 2048, None, 1, 2048))
        for cpu, physical, quota, jobs, budget in cases:
            with self.subTest(cpu=cpu, physical=physical, quota=quota), self.runner(cpu, physical, quota=quota):
                self.assertEqual(ci_pr_resources.hosted_allocation(), scheduler.Allocation(jobs, budget))

    def test_explicit_and_parent_worker_limits_reach_nested_tools_and_bootstrap(self):
        import bootstrap_compiler
        import ouro_build

        limits = {"OURO_JOBS": "6", "OURO_FRONTEND_JOBS": "1", "RAYON_NUM_THREADS": "2",
                  scheduler.JOBS_ENV: "3", scheduler.MEMORY_ENV: "6144"}
        with self.runner(8, 16384, env=limits):
            output, log = StringIO(), StringIO()
            with redirect_stdout(output), redirect_stderr(log):
                self.assertEqual(ci_pr_resources.main([]), 0)
            resolved = dict(line.split("=", 1) for line in output.getvalue().splitlines())
            self.assertEqual(resolved, {**limits, "OURO_JOBS": "3"})
            self.assertIn("3 CPU slots, 6144 MiB", log.getvalue())
            with patch.dict(os.environ, resolved):
                self.assertEqual(bootstrap_compiler.bootstrap_worker_plan({"jobs": "auto"}, ouro_build)[:3],
                                 (3, 3, 6144))
                self.assertEqual(bootstrap_compiler.bootstrap_worker_plan({"jobs": 1}, ouro_build)[:3],
                                 (1, 1, 6144))
        with self.runner(8, 32768, env={"OURO_JOBS": "2"}):
            self.assertEqual(ci_pr_resources.hosted_allocation().jobs, 2)
        with self.runner(8, 32768, env={"OURO_JOBS": "6"}):
            self.assertEqual(ci_pr_resources.hosted_allocation().jobs, 6)

    def test_parent_memory_respects_current_host_and_cgroup_without_a_second_reserve(self):
        for physical, quota, jobs, budget in ((8192, None, 4, 6144), (4096, 8192, 2, 4096),
                                              (8192, 5120, 3, 5120), (2048, None, 1, 2048)):
            with self.subTest(physical=physical, quota=quota), self.runner(
                    4, physical, quota=quota, env={scheduler.MEMORY_ENV: "6144"}):
                self.assertEqual(ci_pr_resources.hosted_allocation(), scheduler.Allocation(jobs, budget))

    def test_invalid_budget_or_wrong_platform_emits_no_environment(self):
        for physical, quota, env, platform, message in (
                (None, None, {}, "linux", "memory is unknown"), (8192, 0, {}, "linux", "no memory"),
                (8192, None, {"OURO_JOBS": "bad"}, "linux", "OURO_JOBS"),
                (8192, None, {"OURO_FRONTEND_JOBS": "bad"}, "linux", "OURO_FRONTEND_JOBS"),
                (8192, None, {}, "darwin", "Linux runner")):
            with self.subTest(message=message), self.runner(4, physical, quota=quota, env=env), patch.object(
                    ci_pr_resources.sys, "platform", platform):
                output, log = StringIO(), StringIO()
                with redirect_stdout(output), redirect_stderr(log):
                    self.assertEqual(ci_pr_resources.main([]), 1)
                self.assertEqual(output.getvalue(), "")
                self.assertIn(message, log.getvalue())


if __name__ == "__main__":
    unittest.main()
