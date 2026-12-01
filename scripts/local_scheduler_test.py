#!/usr/bin/env python3
"""Scheduler limits under CPU affinity, Linux cgroups and parent allocations."""
from __future__ import annotations

from contextlib import contextmanager
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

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


if __name__ == "__main__":
    unittest.main()
