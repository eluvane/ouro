"""Select the CPU and memory budget for a hosted CI job."""
from __future__ import annotations

import argparse
import os
import sys
import time

import bootstrap_compiler
from local_scheduler import MAX_CPU_SLOTS, MEMORY_ENV, Allocation, available_memory_mib, bounded_jobs, positive_integer
from repo_support import available_memory_mb


def hosted_allocation() -> Allocation:
    if sys.platform not in {"darwin", "linux", "win32"}:
        raise ValueError(f"unsupported hosted CI platform: {sys.platform}")
    raw = os.environ.get("OURO_JOBS") or "auto"
    requested = bounded_jobs(MAX_CPU_SLOTS if raw == "auto" else positive_integer(raw, "OURO_JOBS"))
    memory = available_memory_mib(minimum_mib=bootstrap_compiler.MEMORY_MIB)
    if memory is None:
        raise ValueError(f"available memory is unknown on {sys.platform}")
    # An inherited allocation already accounts for headroom. It cannot grant
    # more memory than the runner has available at job setup.
    if MEMORY_ENV in os.environ and (physical := available_memory_mb()) is not None:
        memory = min(memory, physical)
    if sys.platform == "darwin" and MEMORY_ENV not in os.environ and memory > 0:
        samples = [str(memory)]
        for _ in range(3):
            if memory >= bootstrap_compiler.MEMORY_MIB and (
                raw != "auto"
                or bootstrap_compiler.bootstrap_resources(requested, memory_budget_mib=memory)[0] == requested
            ):
                break
            time.sleep(1)
            observed = available_memory_mib(minimum_mib=bootstrap_compiler.MEMORY_MIB)
            samples.append(str(observed) if observed is not None else "unknown")
            if observed is not None:
                memory = observed
        if len(samples) > 1:
            print(f"Hosted CI memory samples for {requested} CPU slots: {', '.join(samples)} MiB", file=sys.stderr)
    if memory < 1:
        raise ValueError(f"no memory is available on {sys.platform}")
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
        print(f"Hosted CI resources: {exc}", file=sys.stderr)
        return 1
    print(f"Hosted CI budget: {allocation.jobs} CPU slots, {allocation.memory_mib} MiB across children", file=sys.stderr)
    for name, value in env.items():
        print(f"{name}={value}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
