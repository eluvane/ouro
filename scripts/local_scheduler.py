"""Allocate CPU slots and memory to local tasks and their subprocesses."""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import time
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from dataclasses import dataclass
from mmap import PAGESIZE
from pathlib import Path, PurePosixPath
from threading import Lock
from typing import TYPE_CHECKING

from repo_support import available_memory_mb, hash_json, sha256_file

if TYPE_CHECKING:
    from collections.abc import Iterator, Mapping

JOBS_ENV = "OURO_SCHEDULER_JOBS"
MEMORY_ENV = "OURO_SCHEDULER_MEMORY_MIB"
MAX_CPU_SLOTS = 20
DEFAULT_JOBS = MAX_CPU_SLOTS
MEMORY_HEADROOM_MIB = 1024
MIB = 1024 * 1024


def positive_integer(value: str, name: str) -> int:
    try:
        number = int(value)
    except ValueError as exc:
        raise ValueError(f"{name} must be a positive integer") from exc
    if number < 1:
        raise ValueError(f"{name} must be a positive integer")
    return number


def cgroup_directories(controller: str, proc: Path | None = None) -> Iterator[tuple[str, Path]]:
    if proc is None:
        if sys.platform != "linux":
            return
        proc = Path("/proc/self")
    try:
        memberships = (proc / "cgroup").read_text(encoding="utf-8", errors="surrogateescape").splitlines()
        mounts = (proc / "mountinfo").read_text(encoding="utf-8", errors="surrogateescape").splitlines()
    except FileNotFoundError:
        return
    membership_by_kind = {}
    for row in memberships:
        parts = row.split(":", 2)
        if len(parts) == 3 and parts[2].startswith("/"):
            if not parts[1]:
                membership_by_kind["cgroup2"] = PurePosixPath(parts[2])
            elif controller in parts[1].split(","):
                membership_by_kind["cgroup"] = PurePosixPath(parts[2])
    for row in mounts:
        mount, _, filesystem = row.partition(" - ")
        mount_fields, fs = mount.split(), filesystem.split()
        if len(mount_fields) < 5 or len(fs) < 3 or fs[0] not in membership_by_kind:
            continue
        if fs[0] == "cgroup" and controller not in fs[2].split(","):
            continue
        root, destination = [re.sub(r"\\([0-7]{3})", lambda match: chr(int(match[1], 8)), field)
                             for field in mount_fields[3:5]]
        membership = membership_by_kind[fs[0]]
        # A private cgroup namespace reports membership relative to its own root.
        relative = membership.relative_to(root) if membership.is_relative_to(root) else membership.relative_to("/")
        mountpoint = Path(destination)
        path = mountpoint if ".." in relative.parts else mountpoint.joinpath(*relative.parts)
        while True:
            yield fs[0], path
            if path == mountpoint:
                break
            path = path.parent


def _read_cgroup_value(path: Path) -> str | None:
    try:
        return path.read_text(encoding="ascii").strip()
    except FileNotFoundError:
        return None


def cgroup_cpu_slots() -> int | None:
    limits = []
    for kind, path in cgroup_directories("cpu"):
        if kind == "cgroup2":
            value = _read_cgroup_value(path / "cpu.max")
            if value is None:
                continue
            fields = value.split()
            if len(fields) != 2:
                return 1
            quota, period = fields
            if quota == "max":
                continue
        else:
            quota = _read_cgroup_value(path / "cpu.cfs_quota_us")
            if quota in (None, "-1"):
                continue
            period = _read_cgroup_value(path / "cpu.cfs_period_us")
        if not quota.isdecimal() or not period or not period.isdecimal() or int(period) == 0:
            return 1
        limits.append(max(1, int(quota) // int(period)))
    return min(limits, default=None)


def cgroup_memory_mib() -> int | None:
    limits = []
    for kind, path in cgroup_directories("memory"):
        limit_name, used_name = (("memory.max", "memory.current") if kind == "cgroup2"
                                 else ("memory.limit_in_bytes", "memory.usage_in_bytes"))
        limit = _read_cgroup_value(path / limit_name)
        if limit in (None, "max", "-1"):
            continue
        # The v1 unlimited value is LONG_MAX rounded down to a kernel page.
        if kind == "cgroup" and limit.isdecimal() and int(limit) == ((1 << 63) - 1) // PAGESIZE * PAGESIZE:
            continue
        used = _read_cgroup_value(path / used_name)
        if not limit.isdecimal() or not used or not used.isdecimal():
            return 0
        limits.append(max(0, int(limit) - int(used)) // MIB)
    return min(limits, default=None)


def cpu_capacity() -> int:
    cpus = os.cpu_count() or 1
    if hasattr(os, "sched_getaffinity"):
        try:
            cpus = min(cpus, len(os.sched_getaffinity(0)))
        except OSError:
            return 1
    elif os.name == "nt":
        import ctypes
        from ctypes import wintypes

        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.GetCurrentProcess.restype = wintypes.HANDLE
        kernel.GetProcessAffinityMask.argtypes = [wintypes.HANDLE, ctypes.POINTER(ctypes.c_size_t),
                                                  ctypes.POINTER(ctypes.c_size_t)]
        process, system = ctypes.c_size_t(), ctypes.c_size_t()
        if not kernel.GetProcessAffinityMask(kernel.GetCurrentProcess(), ctypes.byref(process), ctypes.byref(system)):
            return 1
        cpus = min(cpus, process.value.bit_count())
    quota = cgroup_cpu_slots()
    return max(1, min(cpus, quota) if quota is not None else cpus)


def bounded_jobs(requested: int) -> int:
    ceiling = os.environ.get(JOBS_ENV)
    if ceiling is not None:
        requested = min(requested, positive_integer(ceiling, JOBS_ENV))
    return min(requested, MAX_CPU_SLOTS, cpu_capacity()) if requested > 1 else requested


def job_request(value: str) -> int:
    return MAX_CPU_SLOTS if value == "auto" else int(value)


def configured_jobs() -> int:
    value = os.environ.get("OURO_JOBS", str(DEFAULT_JOBS))
    return bounded_jobs(MAX_CPU_SLOTS if value == "auto" else positive_integer(value, "OURO_JOBS"))


def available_memory_mib(*, minimum_mib: int = 1, only_if_limited: bool = False) -> int | None:
    ceiling = os.environ.get(MEMORY_ENV)
    quota = cgroup_memory_mib()
    if ceiling is not None:
        # The parent has already reserved headroom for its children.
        assigned = positive_integer(ceiling, MEMORY_ENV)
        return min(assigned, quota) if quota is not None else assigned
    if quota is None and only_if_limited:
        return None
    available = available_memory_mb()
    if quota is not None:
        available = min(available, quota) if available is not None else quota
    if available is None:
        return None
    return min(available, max(minimum_mib, available - MEMORY_HEADROOM_MIB))


@dataclass(frozen=True)
class Task:
    """Tasks in the same named resource group run one at a time."""

    name: str
    dependencies: tuple[str, ...] = ()
    max_jobs: int | None = None
    memory_mib: int = 1024
    base_memory_mib: int = 0
    preferred_jobs: int = 1
    preferred_parallel_memory_mib: int = 0
    resource_group: str | None = None

    def memory_for(self, jobs: int) -> int:
        return self.base_memory_mib + jobs * self.memory_mib


@dataclass(frozen=True)
class Allocation:
    jobs: int
    memory_mib: int

    def environment(self, inherited: Mapping[str, str] | None = None) -> dict[str, str]:
        inherited = os.environ if inherited is None else inherited
        jobs = min(self.jobs, positive_integer(inherited.get(JOBS_ENV, str(self.jobs)), JOBS_ENV))
        memory = min(self.memory_mib, positive_integer(inherited.get(MEMORY_ENV, str(self.memory_mib)), MEMORY_ENV))
        env = {JOBS_ENV: str(jobs), MEMORY_ENV: str(memory), "OURO_JOBS": str(jobs)}
        for name in ("OURO_FRONTEND_JOBS", "RAYON_NUM_THREADS"):
            value = inherited.get(name)
            automatic = value in (None, "") or value == ("auto" if name == "OURO_FRONTEND_JOBS" else "0")
            env[name] = str(jobs if automatic else min(jobs, positive_integer(value, name)))
        return env


def run_tasks(tasks, *, jobs, memory_mib, run, stop=None, failed=None):
    """Run ready tasks under fixed allocations, then reclaim each allocation at exit."""
    tasks = tuple(tasks)
    pending = {task.name: task for task in tasks}
    if jobs < 1 or len(pending) != len(tasks):
        raise ValueError("scheduler requires a positive budget and unique task names")
    jobs = bounded_jobs(jobs)
    imposed_memory = available_memory_mib(only_if_limited=True)
    if imposed_memory is not None:
        memory_mib = min(memory_mib, imposed_memory) if memory_mib is not None else imposed_memory
    minimum_task_memory_mib = float("inf")
    for task in tasks:
        if not all(name in pending for name in task.dependencies):
            raise ValueError(f"{task.name}: unknown scheduler dependency")
        task_memory_mib = task.memory_for(1)
        if (task.memory_mib < 0 or task.base_memory_mib < 0 or task_memory_mib < 1 or task.preferred_jobs < 1
                or task.preferred_parallel_memory_mib < 0
                or (task.max_jobs is not None and task.max_jobs < 1)):
            raise ValueError(f"{task.name}: invalid CPU or memory request")
        if memory_mib is not None and task_memory_mib > memory_mib:
            raise ValueError(f"{task.name}: needs at least {task_memory_mib} MiB, budget is {memory_mib} MiB")
        minimum_task_memory_mib = min(minimum_task_memory_mib, task_memory_mib)

    started = time.perf_counter()
    stats = {"jobs": jobs, "memory_mib": memory_mib, "peak_tasks": 0, "peak_jobs": 0, "peak_memory_mib": 0}
    results = {}
    active = {}
    admissions_stopped = False
    running = {}
    lock = Lock()

    def execute(task, allocation):
        with lock:
            running[task.name] = allocation
            stats["peak_tasks"] = max(stats["peak_tasks"], len(running))
            stats["peak_jobs"] = max(stats["peak_jobs"], sum(lease.jobs for lease in running.values()))
            stats["peak_memory_mib"] = max(stats["peak_memory_mib"], sum(lease.memory_mib for lease in running.values()))
        try:
            return run(task, allocation)
        finally:
            with lock:
                del running[task.name]

    with ThreadPoolExecutor(max_workers=min(jobs, max(1, len(tasks)))) as pool:
        while pending or active:
            free_jobs = jobs - sum(allocation.jobs for _, allocation in active.values())
            free_memory_mib = (memory_mib - sum(allocation.memory_mib for _, allocation in active.values())
                               if memory_mib is not None else float("inf"))
            ready = {}
            busy_groups = {task.resource_group for task, _ in active.values() if task.resource_group is not None}
            if not admissions_stopped:
                for task in pending.values():
                    if (task.memory_for(1) <= free_memory_mib
                            and task.resource_group not in busy_groups
                            and all(name in results for name in task.dependencies)):
                        slots = min(free_jobs, task.max_jobs or jobs, task.preferred_jobs)
                        while task.memory_for(slots) > free_memory_mib:
                            slots -= 1
                        ready[task] = slots
                        if task.resource_group is not None:
                            busy_groups.add(task.resource_group)
                        free_jobs -= slots
                        free_memory_mib -= task.memory_for(slots)
                        if not free_jobs or free_memory_mib < minimum_task_memory_mib:
                            break
            while free_jobs and ready:
                free_jobs_before = free_jobs
                for task, slots in ready.items():
                    if free_jobs and slots < (task.max_jobs or jobs) and task.memory_mib <= free_memory_mib:
                        ready[task] += 1
                        free_jobs -= 1
                        free_memory_mib -= task.memory_mib
                if free_jobs == free_jobs_before:
                    break
            # An optional reserve must leave room for every task already admitted.
            for task, slots in ready.items():
                task_memory_mib = task.memory_for(slots)
                extra_memory_mib = task.preferred_parallel_memory_mib - task_memory_mib
                if memory_mib is not None and slots > 1 and 0 < extra_memory_mib <= free_memory_mib:
                    task_memory_mib += extra_memory_mib
                    free_memory_mib -= extra_memory_mib
                allocation = Allocation(slots, task_memory_mib)
                future = pool.submit(execute, task, allocation)
                active[future] = task, allocation
                del pending[task.name]
            if not active:
                if pending and not admissions_stopped:
                    raise ValueError(f"scheduler dependency cycle: {', '.join(pending)}")
                break
            complete, _ = wait(active, return_when=FIRST_COMPLETED)
            blocked = set()
            for future in tuple(active):
                if future in complete:
                    task, _ = active.pop(future)
                    result = future.result()
                    results[task.name] = result
                    if failed is not None and failed(result):
                        blocked.add(task.name)
                    admissions_stopped = admissions_stopped or (stop is not None and stop(result))
            while blocked and (rejected := [task.name for task in pending.values()
                                            if blocked.intersection(task.dependencies)]):
                blocked.update(rejected)
                for name in rejected:
                    del pending[name]
    stats["elapsed_s"] = round(time.perf_counter() - started, 6)
    return results, stats


class CheckoutSnapshot:
    def __init__(self, source: Path, *, excluded_relative_path: Path | None = None):
        self.source = source
        paths = (Path(os.fsdecode(path)) for path in subprocess.check_output(
            ["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"], cwd=source,
        ).split(b"\0") if path)
        self.paths = tuple(dict.fromkeys(path for path in paths if path != excluded_relative_path))

    def content_key(self, root: Path | None = None) -> str:
        root = self.source if root is None else root
        files = {}
        for path in self.paths:
            source = root / path
            if not source.resolve().is_relative_to(root):
                raise ValueError(f"{path}: source escapes the checkout")
            if source.is_symlink():
                files[path.as_posix()] = ("link", source.readlink().as_posix())
            elif source.is_file():
                files[path.as_posix()] = ("file", sha256_file(source))
        return hash_json(files)

    def copy_to(self, destination: Path, *, git_metadata: bool = False) -> None:
        if git_metadata:
            subprocess.run(["git", "clone", "--quiet", "--local", "--shared", "--no-checkout",
                            ".", destination.as_posix()], check=True, cwd=self.source)
            index = Path(os.fsdecode(subprocess.check_output(
                ["git", "rev-parse", "--path-format=absolute", "--git-path", "index"], cwd=self.source,
            ).rstrip(b"\r\n")))
            if index.is_file():
                for shared_index in index.parent.glob("sharedindex.*"):
                    shutil.copyfile(shared_index, destination / ".git" / shared_index.name)
                shutil.copyfile(index, destination / ".git/index")
        else:
            destination.mkdir(parents=True, exist_ok=False)
        # Each invocation owns its destination. Other checkouts have their own parents.
        prepared_parents: set[Path] = set()
        for path in self.paths:
            source = self.source / path
            target = destination / path
            if not source.resolve().is_relative_to(self.source):
                raise ValueError(f"{path}: source escapes the checkout")
            if source.is_symlink() or source.is_file():
                parent = target.parent
                if parent not in prepared_parents:
                    parent.mkdir(parents=True, exist_ok=True)
                    prepared_parents.add(parent)
                if source.is_symlink():
                    link = source.readlink()
                    if link.is_absolute():
                        raise ValueError(f"{path}: absolute symlink cannot be isolated")
                    target.symlink_to(link, target_is_directory=source.is_dir())
                else:
                    shutil.copy2(source, target)
            elif source.is_dir():
                raise ValueError(f"{path}: nested Git checkout cannot be isolated")
