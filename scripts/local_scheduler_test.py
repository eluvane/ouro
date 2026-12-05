#!/usr/bin/env python3
"""Scheduler limits under CPU affinity, Linux cgroups and parent allocations."""
from __future__ import annotations

from contextlib import contextmanager, redirect_stderr, redirect_stdout
from io import StringIO
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import call, patch

import ci_pr_resources
import local_scheduler as scheduler
import repo_support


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
    @scheduler_host(2)
    def test_busy_resource_group_leaves_the_other_slot_available(self):
        from threading import Event

        started = Event()
        release = Event()
        finished = Event()
        tasks = [scheduler.Task("first", max_jobs=1, resource_group="compile"),
                 scheduler.Task("second", max_jobs=1, resource_group="compile"),
                 scheduler.Task("short", max_jobs=1), scheduler.Task("peer", max_jobs=1),
                 scheduler.Task("dependent", dependencies=("first",), max_jobs=1)]

        def execute(task, _allocation):
            if task.name == "first":
                started.set()
                self.assertTrue(release.wait(timeout=5))
                finished.set()
            elif task.name == "second":
                self.assertTrue(finished.is_set())
            elif task.name == "short":
                self.assertTrue(started.wait(timeout=5))
            elif task.name == "peer":
                self.assertFalse(finished.is_set())
                release.set()
            return task.name

        results, stats = scheduler.run_tasks(tasks, jobs=2, memory_mib=2048, run=execute,
                                             failed=lambda name: name == "first")
        self.assertEqual(set(results), {"first", "second", "short", "peer"})
        self.assertEqual(stats["peak_tasks"], 2)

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


class DarwinMemoryTests(unittest.TestCase):
    VM_STAT = (
        "Mach Virtual Memory Statistics: (page size of {size} bytes)\n"
        "Pages free:                   262144.\n"
        "Pages active:                1310720.\n"
        "Pages inactive:               655360.\n"
        "Pages speculative:            131072.\n"
        "Pages purgeable:               131072.\n"
        "Pages purged:                10485760.\n"
        "Pages occupied by compressor:  65536.\n"
    )

    def test_available_memory_uses_the_host_page_size(self):
        for size, expected in ((4096, 4096), (16384, 16384)):
            with (self.subTest(size=size), patch.object(repo_support.sys, "platform", "darwin"),
                  patch.object(subprocess, "check_output", return_value=self.VM_STAT.format(size=size)) as probe):
                self.assertEqual(repo_support.available_memory_mb(), expected)
                probe.assert_called_once_with(("/usr/bin/vm_stat",), encoding="ascii",
                                              stderr=subprocess.DEVNULL, timeout=2)

    def test_reclaimable_vm_pools_are_not_added_together(self):
        for file_backed, purgeable, expected in ((524288, 393216, 4096), (917504, 655360, 4608),
                                                (917504, 1048576, 5120)):
            stats = self.VM_STAT.format(size=4096).replace("Pages purgeable:               131072.",
                                                          f"Pages purgeable: {purgeable}.")
            stats += f"File-backed pages: {file_backed}.\n"
            with (self.subTest(file_backed=file_backed, purgeable=purgeable),
                  patch.object(repo_support.sys, "platform", "darwin"),
                  patch.object(subprocess, "check_output", return_value=stats)):
                self.assertEqual(repo_support.available_memory_mb(), expected)

    def test_incomplete_or_invalid_memory_snapshot_is_unknown(self):
        stats = self.VM_STAT.format(size=16384)
        for output in ("", self.VM_STAT.format(size=0), self.VM_STAT.format(size=5000),
                       stats.replace("Pages speculative:", "invalid:"),
                       stats.replace("655360.", "-1."), stats + "Pages free: 1.\n",
                       stats + "File-backed pages: 10.\nFile-backed pages: bad\n",
                       stats + "File-backed pages: -1.\n"):
            with (self.subTest(output=output), patch.object(repo_support.sys, "platform", "darwin"),
                  patch.object(subprocess, "check_output", return_value=output)):
                self.assertIsNone(repo_support.available_memory_mb())
        for failure in (FileNotFoundError(), subprocess.TimeoutExpired("/usr/bin/vm_stat", 2),
                        subprocess.CalledProcessError(1, "/usr/bin/vm_stat")):
            with (self.subTest(failure=failure), patch.object(repo_support.sys, "platform", "darwin"),
                  patch.object(subprocess, "check_output", side_effect=failure)):
                self.assertIsNone(repo_support.available_memory_mb())


class HostedPrResourceTests(unittest.TestCase):
    def test_linux_jobs_select_the_budget_before_using_the_compiler(self):
        import ci_gate

        workflow = (ci_gate.ROOT / ".github/workflows/ouro-pr.yml").read_text(encoding="utf-8")
        for name in ("host-compiler", "fast-host", "prepare-test", "prepare-collector", "prepare-repo-gate",
                     "prepare-smith", "kernel-validation", "docs"):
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
        for job_name, budget_name, python, consumer in (
                ("windows-validation", "Select Windows worker budget", "python", "Identify compiler inputs"),
                ("portable-kernel-smoke", "Select macOS worker budget", "python3", "Identify portable compiler inputs")):
            with self.subTest(job=job_name):
                job = ci_gate.workflow_job(workflow, job_name)
                self.assertLess(job.index("- name: " + budget_name), job.index("- name: " + consumer))
                budget = ci_gate.workflow_step(job, budget_name)
                self.assertEqual(ci_gate.workflow_field(budget, "OURO_JOBS", 10), "${{ vars.OURO_PR_JOBS || 'auto' }}")
                self.assertEqual(ci_gate.workflow_field(budget, "run", 8), f'{python} scripts/ci_pr_resources.py >> "$GITHUB_ENV"')

    def test_full_and_release_resolve_the_host_budget_before_builds_and_imports(self):
        import ci_gate

        for file, job_name, budget_name, consumer in (
                ("ouro-nightly-full.yml", "host-compiler", "Select host compiler worker budget", "Identify compiler inputs"),
                ("ouro-nightly-full.yml", "validation", "Select validation worker budget", "Verify and install host compiler"),
                ("ouro-release.yml", "toolchain", "Select toolchain worker budget", "Build and verify compact toolchain archives")):
            with self.subTest(job=job_name):
                workflow = (ci_gate.ROOT / ".github/workflows" / file).read_text(encoding="utf-8")
                job = ci_gate.workflow_job(workflow, job_name)
                self.assertLess(job.index("- name: " + budget_name), job.index("- name: " + consumer))
                budget = ci_gate.workflow_step(job, budget_name)
                self.assertEqual(ci_gate.workflow_field(budget, "run", 8), 'python scripts/ci_pr_resources.py >> "$GITHUB_ENV"')

    @contextmanager
    def runner(self, cpu, physical, *, quota=None, env=None, platform="linux"):
        with (patch.dict(os.environ, env or {}, clear=True), patch.object(ci_pr_resources.sys, "platform", platform),
              patch.object(scheduler, "cpu_capacity", return_value=cpu),
              patch.object(scheduler, "cgroup_memory_mib", return_value=quota),
              patch.object(scheduler, "available_memory_mb", return_value=physical),
              patch.object(ci_pr_resources, "available_memory_mb", return_value=physical)):
            yield

    def test_auto_workers_fit_effective_cpu_and_memory(self):
        cases = ((8, 16384, None, 8, 15360), (48, 49152, None, 20, 48128),
                 (2, 16384, None, 2, 15360), (1, 16384, None, 1, 15360),
                 (8, 8192, 7168, 4, 6144), (8, 8192, 7167, 3, 6143), (8, 8192, 4096, 1, 3072),
                 (4, None, 7168, 4, 6144), (4, 2048, None, 1, 2048))
        for cpu, physical, quota, jobs, budget in cases:
            with self.subTest(cpu=cpu, physical=physical, quota=quota), self.runner(cpu, physical, quota=quota):
                self.assertEqual(ci_pr_resources.hosted_allocation(), scheduler.Allocation(jobs, budget))

    def test_macos_and_windows_auto_use_observed_cpu_and_memory(self):
        for platform, cpu, physical, jobs, budget in (
                ("darwin", 8, 18432, 8, 17408), ("darwin", 3, 8192, 3, 7168),
                ("win32", 12, 7168, 4, 6144), ("win32", 1, 512, 1, 512)):
            with self.subTest(platform=platform, cpu=cpu), self.runner(cpu, physical, platform=platform):
                self.assertEqual(ci_pr_resources.hosted_allocation(), scheduler.Allocation(jobs, budget))

    def test_unknown_darwin_memory_can_use_a_parent_allocation(self):
        limits = {scheduler.JOBS_ENV: "2", scheduler.MEMORY_ENV: "512"}
        with self.runner(8, None, env=limits, platform="darwin"):
            self.assertEqual(ci_pr_resources.hosted_allocation(), scheduler.Allocation(1, 512))

    def test_darwin_portable_uses_measured_reclaimable_memory_for_bootstrap(self):
        import bootstrap_compiler

        for inactive in (154880, 153600):
            stats = ("Mach Virtual Memory Statistics: (page size of 16384 bytes)\n"
                     f"Pages free: 32000.\nPages inactive: {inactive}.\nPages speculative: 9600.\n"
                     "Pages purgeable: 12800.\nFile-backed pages: 166400.\n")
            with (self.subTest(inactive=inactive), self.runner(3, None, platform="darwin"),
                  patch.object(scheduler, "available_memory_mb", repo_support.available_memory_mb),
                  patch.object(subprocess, "check_output", return_value=stats),
                  patch.object(ci_pr_resources.time, "sleep"), redirect_stderr(StringIO())):
                allocation = ci_pr_resources.hosted_allocation()
                self.assertEqual(allocation, scheduler.Allocation(1, 3072))
                with patch.dict(os.environ, allocation.environment()):
                    self.assertEqual(bootstrap_compiler.allocated_memory(), 3072)

    def test_darwin_auto_recovers_workers_at_the_exact_bootstrap_minimum(self):
        with (self.runner(4, None, env={"OURO_JOBS": "auto"}, platform="darwin"),
              patch.object(scheduler, "available_memory_mb", side_effect=[4096, 8109]) as probe,
              patch.object(ci_pr_resources.time, "sleep") as sleep, redirect_stderr(StringIO()) as log):
            self.assertEqual(ci_pr_resources.hosted_allocation(), scheduler.Allocation(4, 7085))
            sleep.assert_called_once_with(1)
            self.assertEqual(probe.call_count, 2)
            self.assertIn("4 CPU slots: 3072, 7085 MiB", log.getvalue())

    def test_darwin_rechecks_a_shortfall_without_raising_the_measured_budget(self):
        cases = (([3070, 4096, 6144], scheduler.Allocation(3, 5120), "3070, 3072, 5120"),
                 ([3070, 3060, None, 3050], scheduler.Allocation(1, 3050), "3070, 3060, unknown, 3050"))
        for samples, expected, readings in cases:
            with (self.subTest(samples=samples), self.runner(3, None, platform="darwin"),
                  patch.object(scheduler, "available_memory_mb", side_effect=samples),
                  patch.object(ci_pr_resources.time, "sleep") as sleep, redirect_stderr(StringIO()) as log):
                self.assertEqual(ci_pr_resources.hosted_allocation(), expected)
                self.assertEqual(sleep.call_args_list, [call(1)] * (len(samples) - 1))
                self.assertIn(f"3 CPU slots: {readings} MiB", log.getvalue())

    def test_darwin_resampling_uses_the_latest_known_budget(self):
        cases = (([4096] * 4, "3072, 3072, 3072, 3072"),
                 ([4096, 6300, 4000, None], "3072, 5276, 3072, unknown"))
        for samples, readings in cases:
            with (self.subTest(samples=samples), self.runner(4, None, platform="darwin"),
                  patch.object(scheduler, "available_memory_mb", side_effect=samples) as probe,
                  patch.object(ci_pr_resources.time, "sleep") as sleep, redirect_stderr(StringIO()) as log):
                self.assertEqual(ci_pr_resources.hosted_allocation(), scheduler.Allocation(1, 3072))
                self.assertEqual(probe.call_count, 4)
                self.assertEqual(sleep.call_args_list, [call(1)] * 3)
                self.assertIn(f"4 CPU slots: {readings} MiB", log.getvalue())

    def test_darwin_resampling_rejects_an_exhausted_budget(self):
        with (self.runner(4, None, platform="darwin"),
              patch.object(scheduler, "available_memory_mb", side_effect=[4096, 6300, 0, None]),
              patch.object(ci_pr_resources.time, "sleep"),
              redirect_stdout(StringIO()) as output, redirect_stderr(StringIO()) as log):
            self.assertEqual(ci_pr_resources.main([]), 1)
            self.assertEqual(output.getvalue(), "")
            self.assertIn("4 CPU slots: 3072, 5276, 0, unknown MiB", log.getvalue())
            self.assertIn("no memory is available on darwin", log.getvalue())

    def test_darwin_explicit_jobs_resample_only_to_reach_bootstrap_minimum(self):
        cases = (("4", [4096], scheduler.Allocation(2, 4096)),
                 ("2", [3050, 8192], scheduler.Allocation(2, 8192)),
                 ("4", [3050, 3072], scheduler.Allocation(1, 3072)))
        for requested, budgets, expected in cases:
            with (self.subTest(requested=requested, budgets=budgets),
                  self.runner(4, None, env={"OURO_JOBS": requested}, platform="darwin"),
                  patch.object(ci_pr_resources, "available_memory_mib", side_effect=budgets) as probe,
                  patch.object(ci_pr_resources.time, "sleep") as sleep, redirect_stderr(StringIO())):
                self.assertEqual(ci_pr_resources.hosted_allocation(), expected)
                self.assertEqual(probe.call_args_list, [call(minimum_mib=3072)] * len(budgets))
                self.assertEqual(sleep.call_args_list, [call(1)] * (len(budgets) - 1))

    def test_skips_resampling_outside_darwin_or_when_auto_has_enough_memory(self):
        for platform, cpu, physical, env, budget in (
                ("linux", 4, 4096, {}, 3072), ("win32", 4, 4096, {}, 3072),
                ("darwin", 1, 4096, {}, 3072), ("darwin", 4, 4096, {scheduler.JOBS_ENV: "1"}, 3072)):
            with (self.subTest(platform=platform, cpu=cpu, env=env),
                  self.runner(cpu, physical, env=env, platform=platform),
                  patch.object(scheduler, "available_memory_mb", return_value=physical) as probe,
                  patch.object(ci_pr_resources.time, "sleep") as sleep):
                self.assertEqual(ci_pr_resources.hosted_allocation(), scheduler.Allocation(1, budget))
                probe.assert_called_once_with()
                sleep.assert_not_called()

    def test_darwin_reclaimable_memory_cannot_raise_the_parent_cap(self):
        import bootstrap_compiler

        with (self.runner(3, 8192, env={scheduler.MEMORY_ENV: "3050"}, platform="darwin"),
              patch.object(ci_pr_resources.time, "sleep") as sleep):
            allocation = ci_pr_resources.hosted_allocation()
            self.assertEqual(allocation, scheduler.Allocation(1, 3050))
            sleep.assert_not_called()
            with patch.dict(os.environ, allocation.environment()), self.assertRaisesRegex(RuntimeError, "at least 3072 MiB"):
                bootstrap_compiler.allocated_memory()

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
        with self.runner(48, 65536, env={"OURO_JOBS": "999"}):
            self.assertEqual(ci_pr_resources.hosted_allocation().jobs, scheduler.MAX_CPU_SLOTS)

    def test_parent_memory_respects_current_host_and_cgroup_without_a_second_reserve(self):
        for physical, quota, jobs, budget in ((8192, None, 4, 6144), (4096, 8192, 2, 4096),
                                              (8192, 5120, 3, 5120), (2048, None, 1, 2048)):
            with self.subTest(physical=physical, quota=quota), self.runner(
                    4, physical, quota=quota, env={scheduler.MEMORY_ENV: "6144"}):
                self.assertEqual(ci_pr_resources.hosted_allocation(), scheduler.Allocation(jobs, budget))

    def test_invalid_budget_or_wrong_platform_emits_no_environment(self):
        for physical, quota, env, platform, message in (
                (None, None, {}, "linux", "memory is unknown"), (None, None, {}, "darwin", "memory is unknown"),
                (None, None, {}, "win32", "memory is unknown"), (8192, 0, {}, "linux", "no memory"),
                (8192, None, {"OURO_JOBS": "bad"}, "linux", "OURO_JOBS"),
                (8192, None, {"OURO_FRONTEND_JOBS": "bad"}, "linux", "OURO_FRONTEND_JOBS"),
                (8192, None, {}, "freebsd14", "unsupported hosted CI platform")):
            with self.subTest(message=message), self.runner(4, physical, quota=quota, env=env, platform=platform):
                output, log = StringIO(), StringIO()
                with redirect_stdout(output), redirect_stderr(log):
                    self.assertEqual(ci_pr_resources.main([]), 1)
                self.assertEqual(output.getvalue(), "")
                self.assertIn(message, log.getvalue())


if __name__ == "__main__":
    unittest.main()
