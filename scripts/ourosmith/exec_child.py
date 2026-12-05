"""Private limit launcher: establish OS limits before executing tested code."""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path


def apply_rlimit(module, which, candidates):
    last = None
    for pair in candidates:
        try:
            module.setrlimit(which, pair)
        except (OSError, ValueError) as exc:
            last = exc
        else:
            return pair
    if last is not None:
        raise last
    raise ValueError("no rlimit candidates")


def main():
    try:
        arguments = sys.argv[1:]
        shared_job = None
        if arguments[:1] == ["--shared-job"]:
            shared_job, *arguments = arguments[1:]
        limit, *command = arguments
        if not command:
            raise ValueError("missing limited command")
        if os.name == "nt":
            from ctypes import c_int32

            # This file is executed by path; expose the repository's scripts
            # root so the job adapter and its shared host helpers resolve.
            sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
            from ourosmith.windows_job import join

            # Windows job nesting requires parent assignment before child assignment.
            if shared_job is not None:
                join(shared_job)
            join(limit)
            status = subprocess.call(command, executable=command[0])
            # SystemExit takes a signed C status. Keep all bits of the Windows DWORD.
            return c_int32(status).value
        import resource

        if shared_job is not None:
            raise ValueError("shared jobs require Windows")

        memory = int(limit) * 1024 * 1024
        address = memory
        # Darwin rejects finite RLIMIT_AS (EINVAL / "current limit exceeds
        # maximum limit"). Leave AS inherited there; Linux still applies a
        # sticky cap, or a soft-only cap when the host pins the hard value.
        if sys.platform != "darwin":
            _as_soft, as_hard = resource.getrlimit(resource.RLIMIT_AS)
            if as_hard != resource.RLIM_INFINITY and as_hard >= 0:
                address = min(address, as_hard)
            if address < 32 * 1024 * 1024:
                raise ValueError(f"host address-space hard limit {as_hard} is unusable")
            as_pairs = [(address, address), (address, as_hard)]
            slack = 2944 * 1024 * 1024
            if address > slack:
                as_pairs.extend(((slack, slack), (slack, as_hard)))
            apply_rlimit(resource, resource.RLIMIT_AS, as_pairs)
        try:
            _core_soft, core_hard = resource.getrlimit(resource.RLIMIT_CORE)
            apply_rlimit(resource, resource.RLIMIT_CORE, ((0, 0), (0, core_hard)))
        except (OSError, ValueError):
            pass
        # Match the native PE stack reserve. A stack as large as the whole AS
        # budget prevents Python build workers from creating even one thread.
        # Recursive compiler stacks still respect the AS and inherited hard cap.
        # Homebrew/framework CPython on macOS rejects RLIMIT_STACK changes.
        try:
            _soft, hard = resource.getrlimit(resource.RLIMIT_STACK)
            stack = min(address, 128 * 1024 * 1024)
            if hard != resource.RLIM_INFINITY and hard >= 0:
                stack = min(stack, hard)
            resource.setrlimit(resource.RLIMIT_STACK, (stack, hard))
        except (OSError, ValueError):
            pass
        os.nice(5)
        os.execvpe(command[0], command, os.environ)  # noqa: S606 -- parent supplied a resolved executable and scrubbed argv environment
    except (OSError, ValueError) as exc:
        print(f"OURO_SMITH_LIMIT_SETUP: {exc}", file=sys.stderr)
        return 125
    return 125


if __name__ == "__main__":
    raise SystemExit(main())
