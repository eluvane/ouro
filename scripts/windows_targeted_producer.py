"""Build the Windows targeted producer with its inherited CI allocation."""
from __future__ import annotations

import argparse
import os
import subprocess
import sys
from pathlib import Path

from local_scheduler import JOBS_ENV, MEMORY_ENV, bounded_jobs, positive_integer
from ourosmith.limits import run_limited_bytes

ROOT = Path(__file__).resolve().parents[1]
# Match the deadline of the Windows validation job.
WINDOWS_JOB_TIMEOUT_S = 120 * 60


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
        result = run_limited_bytes([*command, str(slots)], cwd=ROOT, env=env,
                                   timeout_s=WINDOWS_JOB_TIMEOUT_S, memory_mb=memory_mib)
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        print(f"WINDOWS_TARGETED_PRODUCER: FAIL {error}", file=sys.stderr)
        return 1

    sys.stdout.buffer.write(result.stdout)
    sys.stdout.buffer.flush()
    sys.stderr.buffer.write(result.stderr)
    sys.stderr.buffer.flush()
    # On Windows the limits helper reports peak job commit in peak_rss_mb.
    print(f"WINDOWS_TARGETED_PRODUCER: FINISH status={result.status} returncode={result.returncode} "
          f"elapsed_s={result.elapsed_s:.3f} peak_job_commit_mib={result.peak_rss_mb:.3f}", file=sys.stderr)
    if result.status == "ok" and result.returncode == 0:
        return 0
    return result.returncode or 1


if __name__ == "__main__":
    raise SystemExit(main())
