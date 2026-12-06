"""Windows job limits, including descendants; no third-party process library.

The parent owns the job. A trusted Python launcher joins it before starting
the tested executable, so generated code cannot run before assignment.
See https://learn.microsoft.com/windows/win32/procthread/job-objects .
"""
from __future__ import annotations

import ctypes
import uuid
from contextlib import contextmanager
from ctypes import wintypes as W

from repo_support import checked_windows_result as checked


class BasicLimits(ctypes.Structure):
    _fields_ = [("process_time", ctypes.c_int64), ("job_time", ctypes.c_int64),
                ("flags", W.DWORD), ("min_working_set", ctypes.c_size_t),
                ("max_working_set", ctypes.c_size_t), ("active_processes", W.DWORD),
                ("affinity", ctypes.c_size_t), ("priority", W.DWORD),
                ("scheduling", W.DWORD)]


class ExtendedLimits(ctypes.Structure):
    _fields_ = [("basic", BasicLimits), ("io", ctypes.c_uint64 * 6),
                ("process_memory", ctypes.c_size_t), ("job_memory", ctypes.c_size_t),
                ("peak_process", ctypes.c_size_t), ("peak_job", ctypes.c_size_t)]


class CompletionPort(ctypes.Structure):
    _fields_ = [("key", ctypes.c_void_p), ("port", W.HANDLE)]


def api(name, result, args):
    fn = getattr(ctypes.WinDLL("kernel32", use_last_error=True), name)
    fn.restype, fn.argtypes = result, args
    return fn


close_handle = api("CloseHandle", W.BOOL, [W.HANDLE])
set_information = api("SetInformationJobObject", W.BOOL, [W.HANDLE, ctypes.c_int, ctypes.c_void_p, W.DWORD])
JOB_EXTENDED_LIMITS = 9
JOB_LIMIT_AFFINITY = 0x0010
JOB_LIMIT_MEMORY = 0x0200
JOB_LIMIT_DIE_ON_UNHANDLED_EXCEPTION = 0x0400
JOB_LIMIT_KILL_ON_CLOSE = 0x2000
JOB_LIMIT_SUBSET_AFFINITY = 0x4000
MIB = 1024 * 1024


def _process_affinity_mask(current: int) -> int:
    process, system = ctypes.c_size_t(), ctypes.c_size_t()
    get_affinity = api("GetProcessAffinityMask", W.BOOL,
                       [W.HANDLE, ctypes.POINTER(ctypes.c_size_t), ctypes.POINTER(ctypes.c_size_t)])
    checked(get_affinity(current, ctypes.byref(process), ctypes.byref(system)))
    return process.value & system.value


def _processor_group_count() -> int:
    return checked(api("GetActiveProcessorGroupCount", W.WORD, [])())


def cpu_affinity_masks(*, single_group_only: bool = False) -> tuple[int, ...]:
    if single_group_only and _processor_group_count() != 1:
        return ()
    current = api("GetCurrentProcess", W.HANDLE, [])()
    mask = _process_affinity_mask(current)
    return tuple(1 << bit for bit in range(mask.bit_length()) if mask & (1 << bit))


def _single_group_affinity_mask(current: int) -> int:
    groups = _processor_group_count()
    if groups != 1:
        raise OSError(f"Windows CPU subset requires one active processor group, found {groups}")
    mask = _process_affinity_mask(current)
    if not mask:
        raise OSError("Windows did not report an available process affinity mask")
    return mask


def _subset_affinity(cpu_masks: tuple[int, ...]) -> int:
    if not isinstance(cpu_masks, tuple) or not cpu_masks:
        raise ValueError("Windows Job CPU masks require a nonempty tuple")
    mask = 0
    for bit in cpu_masks:
        if type(bit) is not int or bit <= 0 or bit.bit_count() != 1 or mask & bit:
            raise ValueError("Windows Job CPU masks require distinct single-bit integers")
        mask |= bit
    current = api("GetCurrentProcess", W.HANDLE, [])()
    allowed = _single_group_affinity_mask(current)
    if mask & ~allowed:
        raise ValueError(f"Windows Job CPU affinity {mask:#x} exceeds the process affinity {allowed:#x}")
    return mask


@contextmanager
def single_cpu_phase():
    """Narrow this process. A Job can still give children its full affinity mask."""
    current = api("GetCurrentProcess", W.HANDLE, [])()
    original = _single_group_affinity_mask(current)
    first = original & -original
    set_affinity = api("SetProcessAffinityMask", W.BOOL, [W.HANDLE, ctypes.c_size_t])
    try:
        checked(set_affinity(current, first))
        if _process_affinity_mask(current) != first:
            raise OSError("Windows did not apply the single CPU process affinity")
        yield
    finally:
        checked(set_affinity(current, original))
        if _process_affinity_mask(current) != original:
            raise OSError("Windows did not restore the original process affinity")


def _job_limits(handle) -> ExtendedLimits:
    limits = ExtendedLimits()
    checked(api("QueryInformationJobObject", W.BOOL,
                [W.HANDLE, ctypes.c_int, ctypes.c_void_p, W.DWORD, ctypes.c_void_p])(
                    handle, JOB_EXTENDED_LIMITS, ctypes.byref(limits), ctypes.sizeof(limits), None))
    return limits


class Job:
    def __init__(self, memory_mb: int, *, cpu_mask: int | None = None, cpu_masks: tuple[int, ...] | None = None):
        if cpu_mask is not None and (cpu_mask <= 0 or cpu_mask.bit_count() != 1):
            raise ValueError("a constrained job requires a single CPU affinity bit")
        if cpu_mask is not None and cpu_masks is not None:
            raise ValueError("Windows Job CPU mask and subset are mutually exclusive")
        affinity = cpu_mask if cpu_masks is None else _subset_affinity(cpu_masks)
        memory = memory_mb * MIB
        self.name = "Local\\OuroSmith-" + uuid.uuid4().hex
        self.handle = checked(api("CreateJobObjectW", W.HANDLE, [ctypes.c_void_p, W.LPCWSTR])(None, self.name))
        self.port = None
        try:
            limits = ExtendedLimits()
            limits.basic.flags = JOB_LIMIT_MEMORY | JOB_LIMIT_KILL_ON_CLOSE | JOB_LIMIT_DIE_ON_UNHANDLED_EXCEPTION
            if affinity is not None:
                limits.basic.flags |= JOB_LIMIT_AFFINITY
                limits.basic.affinity = affinity
            if cpu_masks is not None and len(cpu_masks) > 1:
                limits.basic.flags |= JOB_LIMIT_SUBSET_AFFINITY
            limits.job_memory = memory
            checked(set_information(self.handle, JOB_EXTENDED_LIMITS, ctypes.byref(limits), ctypes.sizeof(limits)))
            if cpu_masks is not None:
                effective = _job_limits(self.handle)
                if (effective.basic.flags != limits.basic.flags or effective.basic.affinity != affinity
                        or effective.job_memory != memory):
                    raise OSError("Windows did not apply the requested Job CPU affinity and memory limits")
            self.port = checked(api("CreateIoCompletionPort", W.HANDLE,
                                    [W.HANDLE, W.HANDLE, ctypes.c_size_t, W.DWORD])(
                                        W.HANDLE(-1), None, 0, 1))
            association = CompletionPort(1, self.port)
            checked(set_information(self.handle, 7, ctypes.byref(association), ctypes.sizeof(association)))
        except OSError:
            self.close()
            raise

    def memory(self) -> tuple[bool, float]:
        """Drain memory-limit notifications and query committed job memory."""
        event, key, overlapped = W.DWORD(), ctypes.c_size_t(), ctypes.c_void_p()
        get = api("GetQueuedCompletionStatus", W.BOOL,
                  [W.HANDLE, ctypes.POINTER(W.DWORD), ctypes.POINTER(ctypes.c_size_t),
                   ctypes.POINTER(ctypes.c_void_p), W.DWORD])
        exceeded = False
        while get(self.port, ctypes.byref(event), ctypes.byref(key), ctypes.byref(overlapped), 0):
            exceeded |= event.value in {9, 10}
        return exceeded, _job_limits(self.handle).peak_job / MIB

    def terminate(self):
        checked(api("TerminateJobObject", W.BOOL, [W.HANDLE, W.UINT])(self.handle, 1))

    def close(self):
        if self.handle:
            close_handle(self.handle)
            self.handle = None
        if self.port:
            close_handle(self.port)
            self.port = None


def join(name: str):
    job = checked(api("OpenJobObjectW", W.HANDLE, [W.DWORD, W.BOOL, W.LPCWSTR])(1, False, name))
    try:
        current = api("GetCurrentProcess", W.HANDLE, [])()
        checked(api("AssignProcessToJobObject", W.BOOL, [W.HANDLE, W.HANDLE])(job, current))
    finally:
        checked(close_handle(job))
