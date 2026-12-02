"""Select the CPU and memory budget for a Linux PR job."""
from __future__ import annotations

import argparse
import os
import sys

import bootstrap_compiler
from local_scheduler import MEMORY_ENV, Allocation, available_memory_mib, bounded_jobs, positive_integer
from repo_support import available_memory_mb

AUTO_JOBS = 4


def hosted_allocation() -> Allocation:
    if sys.platform != "linux":
        raise ValueError("the PR resource policy requires a Linux runner")
    raw = os.environ.get("OURO_JOBS") or "auto"
    requested = bounded_jobs(AUTO_JOBS if raw == "auto" else positive_integer(raw, "OURO_JOBS"))
    memory = available_memory_mib(minimum_mib=bootstrap_compiler.MEMORY_MIB)
    if memory is None:
        raise ValueError("available Linux PR memory is unknown")
    # An inherited allocation already accounts for headroom. It cannot grant
    # more memory than the runner has available at job setup.
    if MEMORY_ENV in os.environ and (physical := available_memory_mb()) is not None:
        memory = min(memory, physical)
    if memory < 1:
        raise ValueError("no memory is available for a Linux PR job")
    if memory < bootstrap_compiler.MEMORY_MIB:
        # A small gate can still run. Bootstrap enforces its own command minimum.
        return Allocation(1, memory)
    workers, _command_memory, _note = bootstrap_compiler.bootstrap_resources(requested, memory_budget_mib=memory)
    return Allocation(workers, memory)


def main(argv: list[str] | None = None) -> int:
    argparse.ArgumentParser(description=__doc__).parse_args(argv)
    try:
        allocation = hosted_allocation()
        env = allocation.environment()
    except (OSError, RuntimeError, ValueError) as exc:
        print(f"Linux PR resources: {exc}", file=sys.stderr)
        return 1
    print(f"Linux PR budget: {allocation.jobs} CPU slots, {allocation.memory_mib} MiB across children", file=sys.stderr)
    for name, value in env.items():
        print(f"{name}={value}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
