#!/usr/bin/env sh
set -eu

cd "$(dirname "$0")/.."
# shellcheck source=scripts/python.sh
. scripts/python.sh
cc=${CC:-gcc}
"${PYTHON:?native Windows Python is required}" -c '
import os, platform, subprocess, sys
if os.name != "nt" or platform.machine().lower() not in ("amd64", "x86_64") or sys.maxsize <= 2**32:
    raise SystemExit("windows-targeted requires 64-bit Python on Windows x86-64")
target = subprocess.check_output([sys.argv[1], "-dumpmachine"], text=True, timeout=10).strip()
if target != "x86_64-w64-mingw32":
    raise SystemExit(f"windows-targeted requires x86_64-w64-mingw32, got {target}")
' "$cc"

mkdir -p _build/ci/windows-targeted
work=$(mktemp -d _build/ci/windows-targeted/run.XXXXXX)
compiler=${OURO_C_BUILD_DIR:-_build/c}/ouro1
producer=$work/ouro-native-build.exe
"$PYTHON" scripts/windows_targeted_producer.py "$producer" --compiler "$compiler"
export OURO_SCHEDULER_JOBS=1 OURO_JOBS=1 OURO_FRONTEND_JOBS=1 RAYON_NUM_THREADS=1

"$PYTHON" scripts/windows_kernel_artifact.py --producer "$producer"

check_binary64() {
    name=$1
    shift
    if "$PYTHON" scripts/native_binary64_suite.py "$work/$name.exe" "$@" >"$work/$name.log" 2>&1; then
        cat "$work/$name.log"
    else
        status=$?
        cat "$work/$name.log" >&2
        return "$status"
    fi
}
check_exit() {
    "$PYTHON" -c '
import subprocess, sys
image, expected = sys.argv[1:]
status = subprocess.run([image], timeout=10).returncode
if status != int(expected):
    raise SystemExit(f"WINDOWS_TARGETED: FAIL {image} exited with {status}, expected {expected}")
' "$1" "$2"
}
"$producer" tests/native_managed/source_binary64.ouro "$work/binary64.exe"
check_binary64 binary64
"$producer" tests/native_managed/source_binary64_abi.ouro "$work/binary64-abi.exe"
check_binary64 binary64-abi --abi-cc "$cc"
"$producer" tests/native_managed/source_browser_u64.ouro "$work/browser-u64.exe"
check_exit "$work/browser-u64.exe" 42
"$producer" tests/native_managed/source_numeric_types.ouro "$work/numeric-types.exe"
check_exit "$work/numeric-types.exe" 42
"$producer" tests/native_managed/source_typed_literals.ouro "$work/typed-literals.exe"
check_exit "$work/typed-literals.exe" 42
"$producer" tests/native_managed/source_operators.ouro "$work/operators.exe"
check_exit "$work/operators.exe" 42
"$producer" tests/language_ergonomics/multimatch_runtime.ouro "$work/multimatch.exe"
check_exit "$work/multimatch.exe" 0
"$producer" tests/native_managed/source_static_arrays.ouro "$work/static-arrays.exe"
check_exit "$work/static-arrays.exe" 42
"$PYTHON" -c '
from pathlib import Path
from struct import unpack_from
import sys
payload = bytes((2, 1)) * 256
image = Path(sys.argv[1]).read_bytes()
pe, = unpack_from("<I", image, 60)
count, optional = unpack_from("<H12xH", image, pe + 6)
sections = pe + 24 + optional
for offset in range(sections, sections + count * 40, 40):
    name, size, start, flags = unpack_from("<8s8xII12xI", image, offset)
    if name.rstrip(b"\0") == b".rdata" and not flags & 0x80000000:
        if payload in image[start:start + size] and image.count(payload) == 1:
            break
else:
    raise SystemExit("WINDOWS_TARGETED: expected one 512-byte U16 table in read-only .rdata")
' "$work/static-arrays.exe"
"$producer" --coil-dispatch build tests/native_execution_contracts/scalar.ouro \
    --noalloc double_word --tailrec double_word --out "$work/contracts.exe"
check_exit "$work/contracts.exe" 0
if "$producer" --coil-dispatch build tests/native_execution_contracts/scalar.ouro \
        --noalloc main --out "$work/rejected-contract.exe" >"$work/contract.log" 2>&1; then
    echo "WINDOWS_TARGETED: FAIL noalloc accepted the external call" >&2
    exit 1
fi
grep -F -- "--noalloc main no local body for symbol " "$work/contract.log"
test ! -e "$work/rejected-contract.exe"
"$cc" -std=c11 -O1 -I runtime tests/browser/u64_runtime_test.c runtime/ouro_rt.c \
    runtime/browser/u64.c -o "$work/browser-u64-runtime.exe"
check_exit "$work/browser-u64-runtime.exe" 0
"$producer" tests/native_managed/process_parallel.ouro "$work/parallel.exe"
"$PYTHON" scripts/frontend_native_parallel.py --binary "$work/parallel.exe" --out "$work/process"

"$PYTHON" scripts/frontend_native_parallel_u32.py --prepare-fault-sources "$work/faults"
"$producer" tests/native_managed/source_parallel_u32.ouro "$work/u32.exe"
for fault in second-launch join; do
    "$producer" "$work/faults/$fault/tests/native_managed/source_parallel_u32.ouro" "$work/$fault.exe"
done
"$PYTHON" scripts/frontend_native_parallel_u32.py --binary "$work/u32.exe" \
    --second-launch-fault-image "$work/second-launch.exe" --join-fault-image "$work/join.exe" --out "$work/u32.json"
echo "WINDOWS_TARGETED: PASS $work"
