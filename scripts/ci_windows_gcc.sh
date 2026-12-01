#!/usr/bin/env bash
set -euo pipefail

case "${1:-}" in
    install)
        choco install mingw --version 16.1.0 --yes --no-progress
        gcc_bin=/c/ProgramData/mingw64/mingw64/bin
        if [ ! -x "$gcc_bin/gcc.exe" ]; then
            echo "Windows toolchain: pinned MinGW gcc is missing" >&2
            exit 1
        fi
        cygpath -w "$gcc_bin" >> "$GITHUB_PATH"
        echo "CC=gcc" >> "$GITHUB_ENV"
        ;;
    verify)
        python - <<'PY'
import os
from pathlib import Path
import shutil
import subprocess

expected = Path("C:/ProgramData/mingw64/mingw64/bin/gcc.exe").resolve()
selected = shutil.which(os.environ["CC"])
if selected is None or Path(selected).resolve() != expected:
    raise SystemExit("Windows toolchain: native Python selected a different gcc")
version = subprocess.check_output([selected, "-dumpfullversion", "-dumpversion"],
                                  text=True, timeout=10).strip()
if version != "16.1.0":
    raise SystemExit("Windows toolchain: pinned gcc version differs: " + version)
target = subprocess.check_output([selected, "-dumpmachine"], text=True, timeout=10).strip()
if target != "x86_64-w64-mingw32":
    raise SystemExit("Windows toolchain: pinned gcc target differs: " + target)
print(f"WINDOWS_GCC: PASS {expected} {version} {target}")
PY
        ;;
    *)
        echo "usage: ci_windows_gcc.sh install|verify" >&2
        exit 2
        ;;
esac
