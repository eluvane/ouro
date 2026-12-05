"""Build the Windows targeted producer with its inherited CI allocation."""
from __future__ import annotations

import argparse
import os
import subprocess
import sys
import time
from contextlib import closing
from pathlib import Path

from local_scheduler import JOBS_ENV, MEMORY_ENV, bounded_jobs, positive_integer

ROOT = Path(__file__).resolve().parents[1]
# Match the deadline of the Windows validation job.
WINDOWS_JOB_TIMEOUT_S = 120 * 60


def run_windows_producer(command: list[str], env: dict[str, str], memory_mib: int) -> int:
    from ourosmith.windows_job import Job

    started = time.monotonic()
    setup = ROOT / "scripts/ourosmith/exec_child.py"
    interpreter = getattr(sys, "_base_executable", sys.executable)
    status = "ok"
    with closing(Job(memory_mib)) as job:
        # Disable Python startup hooks until the launcher joins the Job.
        launcher = [interpreter, "-I", "-B", "-S", str(setup), job.name, command[0], "-u", *command[1:]]
        process = subprocess.Popen(launcher, cwd=ROOT, env=env, stdin=subprocess.DEVNULL,
                                   creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        try:
            process.wait(timeout=WINDOWS_JOB_TIMEOUT_S)
        except subprocess.TimeoutExpired:
            status = "timeout"
        finally:
            if process.poll() is None:
                try:
                    job.terminate()
                finally:
                    # The launcher may still be outside the Job.
                    if process.poll() is None:
                        process.kill()
                    process.wait(timeout=10)
        exceeded, peak_mib = job.memory()

    returncode = process.returncode
    if exceeded:
        status = "memory"
    elif status == "ok" and returncode != 0:
        status = "nonzero"
    print(f"WINDOWS_TARGETED_PRODUCER: FINISH status={status} returncode={returncode} "
          f"elapsed_s={time.monotonic() - started:.3f} peak_job_commit_mib={peak_mib:.3f}", file=sys.stderr, flush=True)
    if status != "ok":
        return returncode or 1
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output")
    parser.add_argument("--compiler", required=True)
    args = parser.parse_args(argv)
    command = [sys.executable, str(ROOT / "scripts/native_tool_build.py"), "tools/native_build.ouro",
               args.output, "--compiler", args.compiler, "--jobs"]
    env = {**os.environ, "OURO_JOBS": "1", "OURO_FRONTEND_JOBS": "1", "RAYON_NUM_THREADS": "1"}
    try:
        if JOBS_ENV not in env or MEMORY_ENV not in env:
            env[JOBS_ENV] = "1"
            return subprocess.run([*command, "1"], cwd=ROOT, env=env, check=False).returncode

        slots = bounded_jobs(positive_integer(env[JOBS_ENV], JOBS_ENV))
        memory_mib = positive_integer(env[MEMORY_ENV], MEMORY_ENV)
        print(f"WINDOWS_TARGETED_PRODUCER: START requested_c_workers={slots} job_memory_mib={memory_mib}",
              file=sys.stderr, flush=True)
        return run_windows_producer([*command, str(slots)], env, memory_mib)
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        print(f"WINDOWS_TARGETED_PRODUCER: FAIL {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
